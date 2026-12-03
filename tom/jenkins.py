import logging as log
from time import sleep
import base64
import tom.network as network
from tom.utils import pretty
import os
from typing import Dict


def builds_in_container(base_branch):
    """Whether the build-in-container job builds the packages of a branch.

    It builds 3.30 and later only. TODO: remove once 3.27.x is EOL, along with
    the BUILD_IN_CONTAINER parameter of pr-pipeline.
    """
    if base_branch == "master":
        return True
    try:
        major, minor, _patch = base_branch.split(".")
        major, minor = int(major), int(minor)
    except ValueError:
        return False  # not a series branch like 3.27.x
    return (major, minor) >= (3, 30)


class Jenkins:
    def __init__(self, url, job, secrets, username):
        self.url = url

        user = secrets["JENKINS_USER"]
        token = secrets["JENKINS_TOKEN"]
        crumb = secrets["JENKINS_CRUMB"] if "JENKINS_CRUMB" in secrets else None

        self.user = user
        self.token = token
        self.crumb = crumb
        self.username = username

        self.auth = base64.b64encode(("%s:%s" % (user, token)).encode()).decode()

        self.headers = {}
        if crumb:
            self.headers["Jenkins-Crumb"] = crumb

        self.job_name = job
        self.job_url = "{}job/{}/".format(self.url, self.job_name)
        self.trigger_url = "{}buildWithParameters/api/json".format(self.job_url)

    def post(self, path, data):
        if os.getenv("TOM") == "PASSIVE":
            print("Would post: " + path)
            return None
        r = network.post(path, data=data, headers=self.headers, auth=self.auth)
        if not (200 <= r.status_code < 300):
            log.error("Unexpected HTTP response from Jenkins: {}".format(r.status_code))
            log.error(str(r.headers))
            log.error(str(r.text))
            raise AssertionError("HTTP response {} from Jenkins".format(r.status_code))

        try:
            return r.headers, r.json()
        except:
            return r.headers, r.text

    def trigger(
        self,
        prs: Dict[str, int] = None,
        branch="master",
        title=None,
        exotics=False,
        user=None,
        docs=False,
        no_tests=False,
        selenium=False,
    ):
        params = {}
        need_slow_build = any(
            repo
            for repo in prs.keys()
            if repo in ["core", "enterprise", "nova", "masterfiles"]
        )
        job = "pr-pipeline"
        # Docs jobs are named after docs branches, e.g. 3.27 (not 3.27.x)
        docs_branch = branch[:-2] if branch.endswith(".x") else branch
        if docs:
            if need_slow_build:
                job = "build-and-deploy-docs-{}".format(docs_branch)
                no_tests = True  # but allow for override if specified
            else:
                job = "fast-build-and-deploy-docs-{}".format(docs_branch)
        else:
            if "documentation" in prs.keys():
                job = "build-and-deploy-docs-{}".format(docs_branch)
                no_tests = False
                # clear configurations filter out so all default packages are generated and tested
                params["CONFIGURATIONS_FILTER"] = ""
        path = "{}job/{}/buildWithParameters/api/json".format(self.url, job)
        branches = ["{}#{}".format(r, p) for r, p in prs.items()]
        branches.append(branch)
        branches = " ".join(branches)
        if not user:
            user = self.username
        if exotics:
            params["RUN_ON_EXOTICS"] = True
        if title is not None:
            description = "{} @{} ({})".format(title, user, branches)
        else:
            description = "Unnamed build ({})".format(user)
        # both build-and-deploy-docs types (fast and regular) can use "pr" as the DOCS_BRANCH
        # this translates to a docs URL of http://buildcache.cfengine.com/packages/build-documentation-pr/jenkins-pr-pipeline-52/output/_site/
        # which includes after build-documentation-pr folder, a folder for the specific pipeline build
        if "build-and-deploy-docs" in path:
            params["DOCS_BRANCH"] = "pr"
        repos_accepted = [
            "core",
            "documentation",
            "documentation-generator",
            "enterprise",
            "masterfiles",
            "nova",
            "misc",
            "nt-docs",
        ]
        if "fast-build-and-deploy-docs" not in path:
            repos_accepted.extend(
                [
                    "libntech",
                    "buildscripts",
                    "mission-portal",
                    "ldap",
                    "mender-qa",
                    "system-testing",
                    "nt-docs",
                ]
            )
            if docs and branch != "master":
                params["BASE_BRANCH"] = "{}.x".format(branch)
            else:
                params["BASE_BRANCH"] = str(branch)
            params["BUILD_IN_CONTAINER"] = builds_in_container(params["BASE_BRANCH"])
            if exotics:
                description += " - WITH EXOTICS"
            if no_tests:
                params["NO_TESTS"] = True
                description += " [NO TESTS]"
        if prs:
            for repo in (r for r in prs.keys() if r in repos_accepted):
                param_name = repo.upper().replace("-", "_")
                assert " " not in param_name
                param_name = param_name + "_REV"
                param_name = param_name.replace("DOCUMENTATION", "DOCS")
                param_name = param_name.replace("GENERATOR", "GEN")
                params[param_name] = str(prs[repo])
        if selenium:
            # We need to run selenium tests on the hub rhel 9 package,
            # so add only it to the filter to avoid building packages
            # for other platforms that we will not use.
            params["CONFIGURATIONS_FILTER"] = (
                'label == "PACKAGES_HUB_x86_64_linux_redhat_9"'
            )
            # The same for build-in-container, a regex matching whole labels
            params["CONTAINER_LABEL_FILTER"] = "PACKAGES_HUB_x86_64_linux_redhat_9"
            params["NO_TESTS"] = True
            params["NO_ACCEPTANCE_TESTS"] = True
            params["NO_DEPLOYMENT_TESTS"] = True
            params["NO_SLOW_DEPLOYMENT_TESTS"] = True
            params["NO_FR_TESTS"] = True
            params["NO_STATIC_CHECKS"] = True
            params["RUN_SELENIUM_TESTS"] = True
            description += " [SELENIUM]"
        params["BUILD_DESC"] = description
        log.info(
            "Triggering build with params: "
            + " ".join(k + "=" + str(v) for k, v in params.items())
        )
        return self.post(path, params)

    def wait_for_queue(self, url):
        log.debug("Queue URL: {}".format(url))
        queue_item = {}
        while "executable" not in queue_item:
            log.info("Waiting for jenkins build in queue")
            sleep(1)
            r = network.get(url + "api/json", headers=self.headers, auth=self.auth)
            assert r.status_code >= 200 and r.status_code < 300
            queue_item = r.json()
        log.debug(pretty(queue_item))

        num = queue_item["executable"]["number"]
        url = queue_item["executable"]["url"]
        return num, url
