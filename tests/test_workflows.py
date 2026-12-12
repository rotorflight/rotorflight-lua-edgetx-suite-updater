"""Every build workflow tests the code and starts the program it built, on every platform.

The workflows are read as text (no YAML library is needed): each job that runs PyInstaller must
run the unit tests and start the built program with --version on all six legs, after the build
and before anything is packaged or uploaded, and neither step may be skipped or allowed to fail.

Run from the repository root: python -m unittest discover -s tests
"""

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOWS = os.path.join(HERE, "..", ".github", "workflows")
BUILD_WORKFLOWS = ("pr.yml", "push.yml", "release.yml", "snapshot.yml")

TESTS_STEP = "Run tests"
START_STEP = "Check the built updater starts and reports its version"
LEGS = {
    ("windows", "x64"), ("windows", "x86"),
    ("macos", "x64"), ("macos", "arm64"),
    ("linux", "x64"), ("linux", "arm64"),
}

JOBS_RE = re.compile(r"^jobs:[ \t]*$", re.MULTILINE)
JOB_RE = re.compile(r"^  ([A-Za-z0-9_-]+):[ \t]*(?:#.*)?$", re.MULTILINE)
STEP_RE = re.compile(r"^      - ", re.MULTILINE)
STEP_NAME_RE = re.compile(r"^      [ -] name:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
LEG_RE = re.compile(r"^          - ", re.MULTILINE)
KEY_RE = re.compile(r"^          [ -] ([a-z_]+):[ \t]*(.+?)[ \t]*$", re.MULTILINE)


def read_workflow(name):
    with open(os.path.join(WORKFLOWS, name), "r", encoding="utf-8") as f:
        return f.read()


def split_at(pattern, text):
    marks = [m.start() for m in pattern.finditer(text)]
    return [text[start:end] for start, end in zip(marks, marks[1:] + [len(text)])]


def jobs(text):
    """{job id: job text} for the jobs under the top-level `jobs:` key."""
    body = text[JOBS_RE.search(text).end():]
    return {JOB_RE.match(chunk).group(1): chunk for chunk in split_at(JOB_RE, body)}


def steps(job_text):
    """[(step name or "", step text)] in the order they run."""
    result = []
    for chunk in split_at(STEP_RE, job_text):
        m = STEP_NAME_RE.search(chunk)
        result.append((m.group(1) if m else "", chunk))
    return result


COMMENT_RE = re.compile(r"(^|[ \t])#.*$")


def code_lines(text):
    """The text without YAML and shell comments: whole comment lines and a trailing " # ..."."""
    lines = (COMMENT_RE.sub("", line).rstrip() for line in text.splitlines())
    return "\n".join(line for line in lines if line.strip())


def ships(step_text):
    """Whether a step packages or uploads the build."""
    code = code_lines(step_text)
    return "upload-artifact" in code or "Compress-Archive" in code or re.search(r"\bzip\b", code) is not None


def legs(job_text):
    """[{matrix key: value}] for each entry of the job's matrix include list."""
    return [dict(KEY_RE.findall(chunk)) for chunk in split_at(LEG_RE, job_text)]


def build_jobs(name):
    found = {job: text for job, text in jobs(read_workflow(name)).items() if "PyInstaller" in code_lines(text)}
    if not found:
        raise AssertionError(f"{name}: no job runs PyInstaller")
    return found


class BuildWorkflowTests(unittest.TestCase):
    def each_build_job(self):
        for name in BUILD_WORKFLOWS:
            for job, text in build_jobs(name).items():
                yield f"{name}:{job}", text

    def step(self, job_text, name):
        found = [text for step_name, text in steps(job_text) if step_name == name]
        self.assertEqual(len(found), 1, f"expected one step named {name!r}")
        return found[0]

    def test_the_job_builds_all_six_legs(self):
        for where, text in self.each_build_job():
            with self.subTest(job=where):
                entries = legs(text)
                self.assertEqual({(e.get("os_name"), e.get("arch")) for e in entries}, LEGS)
                self.assertEqual(len(entries), len(LEGS))
                for e in entries:
                    if e["os_name"] == "windows":
                        # The Windows Python decides the architecture of the build.
                        self.assertEqual(e.get("py_arch"), e["arch"])

    def test_the_job_itself_is_neither_skipped_nor_allowed_to_fail(self):
        for where, text in self.each_build_job():
            with self.subTest(job=where):
                # Keys of the job itself sit at four spaces, before or after `steps:`.
                self.assertNotRegex(code_lines(text), r"(?m)^    (if|continue-on-error):")

    def test_tests_and_start_check_run_on_every_leg(self):
        for where, text in self.each_build_job():
            for name in (TESTS_STEP, START_STEP):
                with self.subTest(job=where, step=name):
                    code = code_lines(self.step(text, name))
                    # An `if:` here is what limited both steps to Linux before. Step keys sit at
                    # eight spaces, or at six after the list marker when a key comes first.
                    self.assertNotRegex(code, r"(?m)^      [ -] (if|continue-on-error):")

    def test_tests_step_runs_the_whole_suite(self):
        for where, text in self.each_build_job():
            with self.subTest(job=where):
                self.assertIn("python -m unittest discover -s tests", code_lines(self.step(text, TESTS_STEP)))

    def test_start_check_runs_the_binary_each_package_ships(self):
        for where, text in self.each_build_job():
            code = code_lines(self.step(text, START_STEP))
            with self.subTest(job=where):
                # bash on every leg, Windows included.
                self.assertRegex(code, r"(?m)^        shell: bash$")
                self.assertIn('BIN="src/dist/rotorflight-lua-edgetx-suite-updater"', code)
                self.assertIn('BIN="${BIN}.exe"', code)
                self.assertIn('BIN="${BIN}.app/Contents/MacOS/rotorflight-lua-edgetx-suite-updater"', code)
                # A Windows pipe can carry a carriage return after the version.
                self.assertIn("REPORTED=\"$(\"${BIN}\" --version | tr -d '\\r')\"", code)
                self.assertIn('test "${REPORTED}" = "${GIT_VER}"', code)
                # A windowed build that fails at start waits on its error dialog.
                self.assertRegex(code, r"(?m)^        timeout-minutes: \d+$")

    def test_checks_sit_between_build_and_packaging(self):
        for where, text in self.each_build_job():
            job_steps = steps(text)
            names = [n for n, _ in job_steps]
            with self.subTest(job=where):
                builds = [i for i, (_, s) in enumerate(job_steps) if "PyInstaller" in code_lines(s)]
                shipping = [i for i, (_, s) in enumerate(job_steps) if ships(s)]
                self.assertTrue(builds and shipping, names)
                for name in (TESTS_STEP, START_STEP):
                    i = names.index(name)
                    self.assertGreater(i, max(builds), f"{name} runs before the build")
                    self.assertLess(i, min(shipping), f"{name} runs after packaging starts")


if __name__ == "__main__":
    unittest.main()
