"""
Tests for guarded issue-to-PR demo workflow artifacts and guardrails-check.sh.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

AI_DEV = Path(__file__).parent.parent
SCRIPTS = AI_DEV / "scripts"
SWE = AI_DEV / "swe-agent"
GUARDRAILS = SCRIPTS / "guardrails-check.sh"
LAUNCHER = SCRIPTS / "run-guarded-issue-job.sh"
JOB_TEMPLATE = SWE / "job-template.yaml"
CONFIGMAP = SWE / "configmap.yaml"
DOCS = SWE / "GUARDED_ISSUE_TO_PR.md"


def _bash_available():
    try:
        subprocess.run(
            ["bash", "--version"], capture_output=True, check=True, text=True
        )
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


def _bash_path(path: Path) -> str:
    """Return a path string usable by the local bash (WSL or Git Bash)."""
    resolved = path.resolve()
    if os.name != "nt":
        return str(resolved)

    posix = resolved.as_posix()  # C:/Users/...
    if len(posix) < 2 or posix[1] != ":":
        return posix

    drive = posix[0].lower()
    rest = posix[2:]  # /Users/...

    # Prefer WSL mount if present (Windows ships System32\bash.exe -> WSL)
    wsl = f"/mnt/{drive}{rest}"
    git_bash = f"/{drive}{rest}"
    try:
        probe = subprocess.run(
            [
                "bash",
                "-c",
                f'test -e "{wsl}" && echo wsl || (test -e "{git_bash}" && echo git || echo none)',
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        kind = (probe.stdout or "").strip()
        if kind == "wsl":
            return wsl
        if kind == "git":
            return git_bash
    except OSError:
        pass
    return wsl


BASH = _bash_available()
requires_bash = pytest.mark.skipif(not BASH, reason="bash not available")


class TestGuardedArtifacts:
    """Static checks that demo workflow files exist and declare acceptance criteria."""

    def test_job_template_exists(self):
        assert JOB_TEMPLATE.is_file()

    def test_job_template_accepts_issue_number_and_label(self):
        text = JOB_TEMPLATE.read_text(encoding="utf-8")
        assert "ISSUE_NUMBER" in text
        assert "ISSUE_LABEL" in text
        assert "GITHUB_OWNER" in text
        assert "GITHUB_REPO" in text
        assert "PATH_ALLOWLIST" in text
        assert "MAX_CHANGED_FILES" in text
        assert "ALLOW_FORCE_PUSH" in text
        assert 'value: "false"' in text  # OPEN_PR / force-push defaults

    def test_job_template_is_valid_yaml(self):
        docs = list(yaml.safe_load_all(JOB_TEMPLATE.read_text(encoding="utf-8")))
        assert len(docs) >= 1
        job = docs[0]
        assert job["kind"] == "Job"
        env = job["spec"]["template"]["spec"]["containers"][0]["env"]
        names = {e["name"] for e in env}
        for required in (
            "ISSUE_NUMBER",
            "ISSUE_LABEL",
            "PATH_ALLOWLIST",
            "MAX_CHANGED_FILES",
            "ALLOW_FORCE_PUSH",
            "OPEN_PR",
            "REQUIRE_HUMAN_APPROVAL",
        ):
            assert required in names

    def test_configmap_has_guardrails_and_runner(self):
        text = CONFIGMAP.read_text(encoding="utf-8")
        assert "guardrails.yaml" in text
        assert "guardrails-check.sh" in text
        assert "run-swe-agent.sh" in text
        assert "REQUIRE_HUMAN_APPROVAL" in text
        assert "PATH_ALLOWLIST" in text
        assert "ALLOW_FORCE_PUSH" in text
        assert "inject_context.py" in text
        assert "retrieve-init.sh" in text
        assert "ENABLE_RAG" in text

    def test_configmap_embeds_match_source_files(self):
        """ConfigMap copies must stay in sync with the scripts the image runs."""
        cm = yaml.safe_load(CONFIGMAP.read_text(encoding="utf-8"))
        pairs = {
            "inject_context.py": AI_DEV / "code-indexer" / "inject_context.py",
            "retrieve-init.sh": SCRIPTS / "retrieve-init.sh",
            "retrieve-code.py": SCRIPTS / "retrieve-code.py",
        }
        for key, path in pairs.items():
            embedded = cm["data"][key].replace("\r\n", "\n").strip() + "\n"
            source = (
                path.read_text(encoding="utf-8").replace("\r\n", "\n").strip() + "\n"
            )
            assert embedded == source, key

    def test_run_swe_agent_uses_materialized_config(self):
        """Rewritten /tmp config must be what sweagent --config receives (#18)."""
        text = CONFIGMAP.read_text(encoding="utf-8")
        # Extract the embedded run-swe-agent.sh body
        start = text.index("run-swe-agent.sh: |")
        body = text[start:]
        assert 'CONFIG_FILE="/tmp/swe-agent-config.yaml"' in body
        assert 'CMD=(sweagent run --config "$CONFIG_FILE")' in body
        # Must not pass the unread mount path after materializing
        assert "sweagent run --config /config/config.yaml" not in body

    def test_run_swe_agent_does_not_pass_open_pr_to_sweagent(self):
        """sweagent must not receive --open_pr; guardrails must run first (#20)."""
        text = CONFIGMAP.read_text(encoding="utf-8")
        start = text.index("run-swe-agent.sh: |")
        body = text[start:]
        # CMD should not append --open_pr
        assert "CMD+=(--open_pr)" not in body
        # sweagent invocation should not have --open_pr in command arguments
        cmd_section = body.split("CMD=(")[1].split('"${CMD[@]}"')[0]
        code_lines = [
            line.strip()
            for line in cmd_section.splitlines()
            if not line.strip().startswith("#")
        ]
        assert not any("--open_pr" in line for line in code_lines)
        # Opening PR must be decoupled and located post-guardrails
        assert "Opening pull request (post-guardrails)" in body
        assert body.index("guardrails-check.sh") < body.index(
            "Opening pull request (post-guardrails)"
        )

    def test_docs_cover_human_approval_and_walkthrough(self):
        assert DOCS.is_file()
        text = DOCS.read_text(encoding="utf-8")
        assert "Human approval" in text or "human approval" in text
        assert "walkthrough" in text.lower() or "Example walkthrough" in text
        assert "PATH_ALLOWLIST" in text or "allowlist" in text.lower()
        assert "force-push" in text.lower() or "force push" in text.lower()
        assert "max" in text.lower()

    def test_launcher_and_checker_exist(self):
        assert GUARDRAILS.is_file()
        assert LAUNCHER.is_file()


@requires_bash
class TestGuardrailsCheckScript:
    """Behavioral tests for guardrails-check.sh."""

    def _run(self, repo: Path, env=None, base="HEAD"):
        """Run guardrails-check; pass options as flags (WSL drops some env vars)."""
        env = env or {}
        cmd = [
            "bash",
            _bash_path(GUARDRAILS),
            "--repo-dir",
            _bash_path(repo),
            "--base",
            base,
        ]
        if "PATH_ALLOWLIST" in env:
            cmd.extend(["--allowlist", env["PATH_ALLOWLIST"]])
        if "MAX_CHANGED_FILES" in env:
            cmd.extend(["--max-files", str(env["MAX_CHANGED_FILES"])])
        if "ALLOW_FORCE_PUSH" in env:
            cmd.extend(["--allow-force-push", env["ALLOW_FORCE_PUSH"]])
        if "ENFORCE_GUARDRAILS" in env:
            cmd.extend(["--enforce", env["ENFORCE_GUARDRAILS"]])

        # Force-push markers must be visible inside the script; inject via bash -c
        force_exports = []
        for key in ("FORCE_PUSH", "GIT_PUSH_FORCE", "GIT_PUSH_OPTS"):
            if key in env:
                force_exports.append(
                    f"export {key}={subprocess.list2cmdline([env[key]])}"
                )

        if force_exports:
            inner = " && ".join(force_exports + [subprocess.list2cmdline(cmd)])
            run_cmd = ["bash", "-c", inner]
        else:
            run_cmd = cmd

        return subprocess.run(
            run_cmd,
            capture_output=True,
            text=True,
            check=False,
        )

    def _git(self, repo: Path, *args):
        subprocess.run(
            ["git", *args],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        )

    @pytest.fixture
    def git_repo(self, temp_dir):
        repo = temp_dir / "repo"
        repo.mkdir()
        self._git(repo, "init")
        self._git(repo, "config", "user.email", "test@example.com")
        self._git(repo, "config", "user.name", "Test")
        (repo / "README.md").write_text("root\n", encoding="utf-8")
        (repo / "ai-dev").mkdir()
        (repo / "ai-dev" / "ok.txt").write_text("ok\n", encoding="utf-8")
        self._git(repo, "add", ".")
        self._git(repo, "commit", "-m", "init")
        # Ensure master/main exists as HEAD for diffs
        return repo

    def test_script_syntax(self):
        result = subprocess.run(
            ["bash", "-n", _bash_path(GUARDRAILS)], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr

    def test_launcher_syntax(self):
        result = subprocess.run(
            ["bash", "-n", _bash_path(LAUNCHER)], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr

    def test_passes_allowlisted_small_change(self, git_repo):
        (git_repo / "ai-dev" / "ok.txt").write_text("changed\n", encoding="utf-8")
        self._git(git_repo, "add", "ai-dev/ok.txt")
        self._git(git_repo, "commit", "-m", "allowlisted")
        # base is parent
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD~1"], cwd=git_repo, text=True
        ).strip()
        result = self._run(
            git_repo,
            env={
                "PATH_ALLOWLIST": "ai-dev/,*.md",
                "MAX_CHANGED_FILES": "10",
                "ALLOW_FORCE_PUSH": "false",
            },
            base=base,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "GUARDRAILS PASSED" in result.stdout

    def test_fails_non_allowlisted_path(self, git_repo):
        secret = git_repo / "secrets"
        secret.mkdir()
        (secret / "token").write_text("x\n", encoding="utf-8")
        self._git(git_repo, "add", "secrets/token")
        self._git(git_repo, "commit", "-m", "bad path")
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD~1"], cwd=git_repo, text=True
        ).strip()
        result = self._run(
            git_repo,
            env={
                "PATH_ALLOWLIST": "ai-dev/",
                "MAX_CHANGED_FILES": "10",
                "ENFORCE_GUARDRAILS": "true",
            },
            base=base,
        )
        assert result.returncode == 1
        assert "not allowlisted" in result.stdout

    def test_fails_max_files(self, git_repo):
        for i in range(3):
            p = git_repo / "ai-dev" / f"f{i}.txt"
            p.write_text(f"{i}\n", encoding="utf-8")
        self._git(git_repo, "add", "ai-dev")
        self._git(git_repo, "commit", "-m", "many files")
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD~1"], cwd=git_repo, text=True
        ).strip()
        result = self._run(
            git_repo,
            env={
                "PATH_ALLOWLIST": "ai-dev/",
                "MAX_CHANGED_FILES": "2",
                "ENFORCE_GUARDRAILS": "true",
            },
            base=base,
        )
        assert result.returncode == 1
        assert "MAX_CHANGED_FILES" in result.stdout

    def test_blocks_force_push_env(self, git_repo):
        result = self._run(
            git_repo,
            env={
                "PATH_ALLOWLIST": "ai-dev/,*.md",
                "MAX_CHANGED_FILES": "10",
                "ALLOW_FORCE_PUSH": "false",
                "FORCE_PUSH": "true",
                "ENFORCE_GUARDRAILS": "true",
            },
            base="HEAD",
        )
        assert result.returncode == 1
        assert "force-push" in result.stdout.lower() or "force" in result.stdout.lower()

    def test_launcher_dry_run_renders_issue_number(self):
        result = subprocess.run(
            [
                "bash",
                _bash_path(LAUNCHER),
                "--repo",
                "acme/demo",
                "--issue",
                "42",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "acme" in result.stdout
        assert "demo" in result.stdout
        assert "42" in result.stdout
        assert "swe-agent-issue-42" in result.stdout
        # OPEN_PR stays false without --approved
        assert "name: OPEN_PR" in result.stdout
        # Placeholder indexer image must not add an init container.
        assert "initContainers:" not in result.stdout

    def test_launcher_dry_run_adds_rag_init_container(self):
        image = "ghcr.io/josh-archer/local-swe-agent/code-indexer:1.2.3"
        result = subprocess.run(
            [
                "bash",
                _bash_path(LAUNCHER),
                "--repo",
                "acme/demo",
                "--issue",
                "42",
                "--indexer-image",
                image,
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        manifest = result.stdout
        assert "initContainers:" in manifest
        assert image in manifest
        assert "/config/retrieve-init.sh" in manifest
        assert "name: rag-context" in manifest
        assert "mountPath: /rag" in manifest
        docs = list(yaml.safe_load_all(manifest))
        job = docs[0]
        pod = job["spec"]["template"]["spec"]
        assert pod["initContainers"][0]["name"] == "retrieve-code"
        assert pod["initContainers"][0]["image"] == image
        mounts = pod["containers"][0]["volumeMounts"]
        assert any(m["mountPath"] == "/rag" for m in mounts)


@requires_bash
class TestRunSweAgentScript:
    """Behavioral tests for embedded run-swe-agent.sh execution."""

    @pytest.fixture
    def runner_env(self, temp_dir):
        """Set up an isolated workspace, script dir, and mocked binaries."""
        script_dir = temp_dir / "scripts"
        script_dir.mkdir()
        cm = yaml.safe_load(CONFIGMAP.read_text(encoding="utf-8"))
        runner_content = cm["data"]["run-swe-agent.sh"]
        guardrails_content = cm["data"]["guardrails-check.sh"]

        runner_script = script_dir / "run-swe-agent.sh"
        guardrails_script = script_dir / "guardrails-check.sh"
        runner_script.write_text(runner_content, encoding="utf-8")
        guardrails_script.write_text(guardrails_content, encoding="utf-8")
        runner_script.chmod(0o755)
        guardrails_script.chmod(0o755)

        config_content = cm["data"]["config.yaml"]
        config_file = script_dir / "config.yaml"
        config_file.write_text(config_content, encoding="utf-8")

        injector_content = cm["data"].get("inject_context.py")
        if injector_content:
            injector_script = script_dir / "inject_context.py"
            injector_script.write_text(injector_content, encoding="utf-8")
            injector_script.chmod(0o755)

        bin_dir = temp_dir / "bin"
        bin_dir.mkdir()

        sweagent_log = temp_dir / "sweagent.log"
        gh_log = temp_dir / "gh.log"
        git_log = temp_dir / "git.log"

        # Mock sweagent
        mock_sweagent = bin_dir / "sweagent"
        mock_sweagent.write_text(
            f'#!/bin/bash\necho "$@" >> "{_bash_path(sweagent_log)}"\nexit 0\n',
            encoding="utf-8",
        )
        mock_sweagent.chmod(0o755)

        # Mock gh
        mock_gh = bin_dir / "gh"
        mock_gh.write_text(
            f'#!/bin/bash\necho "$@" >> "{_bash_path(gh_log)}"\nexit 0\n',
            encoding="utf-8",
        )
        mock_gh.chmod(0o755)

        # Mock git (intercept push, pass through other commands to real git)
        real_git = shutil.which("git") or "/usr/bin/git"
        mock_git = bin_dir / "git"
        mock_git.write_text(
            f"""#!/bin/bash
echo "$@" >> "{_bash_path(git_log)}"
subcmd=""
skip_next=false
for arg in "$@"; do
    if [ "$skip_next" = "true" ]; then
        skip_next=false
        continue
    fi
    case "$arg" in
        -C|-c|--git-dir|--work-tree)
            skip_next=true
            ;;
        --git-dir=*|--work-tree=*)
            ;;
        -*)
            ;;
        *)
            subcmd="$arg"
            break
            ;;
    esac
done
if [ "$subcmd" = "push" ]; then
    if [ "${{MOCK_GIT_PUSH_FAIL:-false}}" = "true" ]; then
        echo "fatal: mock git push failed" >&2
        exit 1
    fi
    exit 0
fi
exec "{_bash_path(Path(real_git))}" "$@"
""",
            encoding="utf-8",
        )
        mock_git.chmod(0o755)

        workspace = temp_dir / "workspace"
        workspace.mkdir()

        repo = workspace / "test-repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        (repo / "README.md").write_text("initial\n", encoding="utf-8")
        (repo / "ai-dev").mkdir()
        (repo / "ai-dev" / "test.txt").write_text("initial\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "init"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "branch", "origin/master"],
            cwd=repo,
            check=True,
            capture_output=True,
        )

        return {
            "runner_script": runner_script,
            "guardrails_script": guardrails_script,
            "config_file": config_file,
            "script_dir": script_dir,
            "bin_dir": bin_dir,
            "workspace": workspace,
            "repo": repo,
            "sweagent_log": sweagent_log,
            "gh_log": gh_log,
            "git_log": git_log,
        }

    def _run_runner(self, runner_env, env_overrides=None):
        base_env = {
            "PATH": f"{runner_env['bin_dir']}:{os.environ.get('PATH', '')}",
            "WORKSPACE": str(runner_env["workspace"]),
            "GITHUB_OWNER": "test-owner",
            "GITHUB_REPO": "test-repo",
            "ISSUE_NUMBER": "42",
            "PATH_ALLOWLIST": "ai-dev/,*.md",
            "MAX_CHANGED_FILES": "10",
            "ALLOW_FORCE_PUSH": "false",
            "ENFORCE_GUARDRAILS": "true",
            "REQUIRE_HUMAN_APPROVAL": "true",
            "HUMAN_APPROVED": "false",
            "OPEN_PR": "false",
        }
        # setup-python can require its library directory to run the retriever.
        # Keep the child environment isolated from other runner variables.
        if os.environ.get("LD_LIBRARY_PATH"):
            base_env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
        if env_overrides:
            base_env.update(env_overrides)

        cmd = ["bash", _bash_path(runner_env["runner_script"])]
        return subprocess.run(
            cmd,
            cwd=runner_env["script_dir"],
            env=base_env,
            capture_output=True,
            text=True,
        )

    def test_run_swe_agent_syntax(self, runner_env):
        result = subprocess.run(
            ["bash", "-n", _bash_path(runner_env["runner_script"])],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr

    def _write_retriever_stub(self, runner_env, body):
        stub = runner_env["script_dir"] / "retriever_stub.py"
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)
        return stub

    def test_rag_context_is_injected_into_system_template(self, runner_env):
        """Retrieved code is appended to the agent system prompt before sweagent."""
        log = runner_env["script_dir"] / "retriever.log"
        stub = self._write_retriever_stub(
            runner_env,
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import os, sys",
                    "from pathlib import Path",
                    "args = sys.argv[1:]",
                    "out = args[args.index('--output') + 1]",
                    "Path(os.environ['RETRIEVER_LOG']).open('a').write(' '.join(args) + '\\n')",
                    "Path(out).write_text(",
                    "    '## Relevant Code Context (retrieved from indexed codebase)\\n\\n'",
                    "    'def stub_retrieved():\\n    return 1\\n',",
                    "    encoding='utf-8',",
                    ")",
                    "",
                ]
            ),
        )
        result = self._run_runner(
            runner_env,
            env_overrides={
                "RETRIEVER_SCRIPT": str(stub),
                "RETRIEVER_LOG": str(log),
                "OPEN_PR": "false",
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr
        config_text = Path("/tmp/swe-agent-config.yaml").read_text(encoding="utf-8")
        loaded = yaml.safe_load(config_text)
        for key in (
            loaded["agent"]["system_template"],
            loaded["agent"]["templates"]["system_template"],
        ):
            assert "def stub_retrieved()" in key
            assert "Relevant Code Context" in key
        assert "Injected RAG context" in result.stdout
        swe_log = runner_env["sweagent_log"].read_text(encoding="utf-8")
        assert "--config" in swe_log
        assert "/tmp/swe-agent-config.yaml" in swe_log

    def test_rag_does_not_retry_without_repo_filter_when_empty(self, runner_env):
        """Runner must NOT fall back to querying all repositories when repo filter has no hits."""
        log = runner_env["script_dir"] / "retriever.log"
        stub = self._write_retriever_stub(
            runner_env,
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import os, sys",
                    "from pathlib import Path",
                    "args = sys.argv[1:]",
                    "out = args[args.index('--output') + 1]",
                    "Path(os.environ['RETRIEVER_LOG']).open('a').write(' '.join(args) + '\\n')",
                    "if '--repo' in args:",
                    "    Path(out).write_text('', encoding='utf-8')",
                    "else:",
                    "    Path(out).write_text('def cross_repo_leak():\\n    return 1\\n', encoding='utf-8')",
                    "",
                ]
            ),
        )
        result = self._run_runner(
            runner_env,
            env_overrides={
                "RETRIEVER_SCRIPT": str(stub),
                "RETRIEVER_LOG": str(log),
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr
        calls = log.read_text(encoding="utf-8").strip().splitlines()
        assert len(calls) == 1
        assert "--repo" in calls[0]
        assert "retrying across all indexed repositories" not in result.stdout
        loaded = yaml.safe_load(
            Path("/tmp/swe-agent-config.yaml").read_text(encoding="utf-8")
        )
        assert "cross_repo_leak" not in loaded["agent"]["system_template"]

    def test_retrieve_init_does_not_retry_without_repo_filter_when_empty(
        self, tmp_path
    ):
        """retrieve-init.sh must query only with --repo and not fall back to all repos."""
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        fake_app = tmp_path / "app"
        fake_app.mkdir()
        log = tmp_path / "calls.log"

        indexer_stub = fake_app / "index_code.py"
        indexer_stub.write_text(
            f"#!/usr/bin/env python3\n"
            f"import sys\n"
            f"from pathlib import Path\n"
            f"Path({str(log)!r}).open('a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            f"args = sys.argv[1:]\n"
            f"if '--output' in args:\n"
            f"    Path(args[args.index('--output') + 1]).write_text('')\n",
            encoding="utf-8",
        )
        indexer_stub.chmod(0o755)

        py_stub = fake_bin / "python3"
        py_stub.write_text(
            f"#!/bin/sh\n" f'exec /usr/bin/python3 {str(indexer_stub)} "$@"\n',
            encoding="utf-8",
        )
        py_stub.chmod(0o755)

        script = AI_DEV / "scripts" / "retrieve-init.sh"
        env = {
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
            "ENABLE_RAG": "true",
            "RETRIEVAL_QUERY": "query text",
            "RAG_REPO": "target-repo",
            "RAG_TOP_K": "5",
        }
        res = subprocess.run(
            ["sh", str(script)],
            env=env,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stdout + res.stderr
        assert "retrying across all indexed repositories" not in res.stdout
        assert "No hits for repo" not in res.stdout
        calls = log.read_text(encoding="utf-8").strip().splitlines()
        assert len(calls) == 1
        assert "--repo target-repo" in calls[0]

    def test_retrieve_init_skips_when_no_repo_set(self, tmp_path):
        """retrieve-init.sh must skip retrieval and not call index_code when no repo is set (B1)."""
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        fake_app = tmp_path / "app"
        fake_app.mkdir()
        log = tmp_path / "calls.log"

        indexer_stub = fake_app / "index_code.py"
        indexer_stub.write_text(
            f"#!/usr/bin/env python3\n"
            f"import sys\n"
            f"from pathlib import Path\n"
            f"Path({str(log)!r}).open('a').write(' '.join(sys.argv[1:]) + '\\n')\n",
            encoding="utf-8",
        )
        indexer_stub.chmod(0o755)

        py_stub = fake_bin / "python3"
        py_stub.write_text(
            f'#!/bin/sh\nexec /usr/bin/python3 {str(indexer_stub)} "$@"\n',
            encoding="utf-8",
        )
        py_stub.chmod(0o755)

        script = AI_DEV / "scripts" / "retrieve-init.sh"
        env = {
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
            "ENABLE_RAG": "true",
            "RETRIEVAL_QUERY": "query text",
            "RAG_REPO": "",
            "GITHUB_REPO": "",
            "RAG_TOP_K": "5",
        }
        res = subprocess.run(
            ["sh", str(script)],
            env=env,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stdout + res.stderr
        assert "No repository specified; skipping RAG retrieval" in res.stdout
        assert not log.exists()

    def test_retrieve_init_and_configmap_do_not_contain_fallback(self):
        """retrieve-init.sh and run-swe-agent.sh must not contain fallback text."""
        init_text = (AI_DEV / "scripts" / "retrieve-init.sh").read_text(
            encoding="utf-8"
        )
        assert "retrying across all indexed repositories" not in init_text
        assert "No hits for repo" not in init_text

        cm_text = CONFIGMAP.read_text(encoding="utf-8")
        assert "retrying across all indexed repositories" not in cm_text
        assert "No hits for repo" not in cm_text

    def test_rag_failure_does_not_block_agent(self, runner_env):
        stub = self._write_retriever_stub(
            runner_env,
            "#!/usr/bin/env python3\nimport sys\nsys.stderr.write('qdrant down\\n')\nsys.exit(1)\n",
        )
        result = self._run_runner(
            runner_env,
            env_overrides={"RETRIEVER_SCRIPT": str(stub), "OPEN_PR": "false"},
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "qdrant down" in result.stderr
        assert runner_env["sweagent_log"].exists()
        loaded = yaml.safe_load(
            Path("/tmp/swe-agent-config.yaml").read_text(encoding="utf-8")
        )
        assert "stub_retrieved" not in loaded["agent"]["system_template"]

    def test_rag_disabled_skips_retriever(self, runner_env):
        marker = runner_env["script_dir"] / "retriever-called"
        stub = self._write_retriever_stub(
            runner_env,
            "#!/usr/bin/env python3\nfrom pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('called')\n",
        )
        result = self._run_runner(
            runner_env,
            env_overrides={
                "ENABLE_RAG": "false",
                "RETRIEVER_SCRIPT": str(stub),
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert not marker.exists()
        assert "DISABLED" in result.stdout

    def test_guardrails_failure_blocks_pr_even_if_approved(self, runner_env):
        # Create a file outside allowlist
        leak = runner_env["repo"] / "leak.py"
        leak.write_text("disallowed\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "."],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "disallowed"],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )

        result = self._run_runner(
            runner_env,
            env_overrides={
                "OPEN_PR": "true",
                "HUMAN_APPROVED": "true",
            },
        )
        assert result.returncode != 0
        assert (
            "GUARDRAILS FAILED" in result.stdout or "Guardrails failed" in result.stderr
        )
        # Verify sweagent was NOT invoked with --open_pr
        swe_log = (
            runner_env["sweagent_log"].read_text()
            if runner_env["sweagent_log"].exists()
            else ""
        )
        assert "--open_pr" not in swe_log
        # Verify gh pr create was NEVER called
        assert not runner_env["gh_log"].exists()

    def test_guardrails_pass_and_approved_opens_pr_post_guardrails(self, runner_env):
        # Create an allowlisted file change
        ok = runner_env["repo"] / "ai-dev" / "test.txt"
        ok.write_text("updated\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "."],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "update"],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )

        result = self._run_runner(
            runner_env,
            env_overrides={
                "OPEN_PR": "true",
                "HUMAN_APPROVED": "true",
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "GUARDRAILS PASSED" in result.stdout
        assert "Opening pull request (post-guardrails)" in result.stdout
        # Verify sweagent was NOT invoked with --open_pr
        swe_log = runner_env["sweagent_log"].read_text()
        assert "--open_pr" not in swe_log
        # Verify dedicated branch was pushed
        git_log = runner_env["git_log"].read_text()
        assert "push -u origin swe-agent/issue-42-" in git_log
        assert "origin HEAD" not in git_log
        # Verify gh pr create WAS called with the dedicated branch as head
        assert runner_env["gh_log"].exists()
        gh_log = runner_env["gh_log"].read_text()
        assert "pr create" in gh_log
        assert "--head swe-agent/issue-42-" in gh_log
        assert "Fixes #42" in gh_log

    def test_missing_guardrails_script_blocks_pr(self, runner_env):
        """Missing guardrails script must prevent PR creation (fail-closed)."""
        ok = runner_env["repo"] / "ai-dev" / "test.txt"
        ok.write_text("updated\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "."],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "update"],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )

        runner_env["guardrails_script"].unlink()

        result = self._run_runner(
            runner_env,
            env_overrides={
                "OPEN_PR": "true",
                "HUMAN_APPROVED": "true",
            },
        )
        assert result.returncode != 0
        assert (
            "Refusing to open pull request" in (result.stdout + result.stderr)
            or "guardrails" in (result.stdout + result.stderr).lower()
        )
        assert not runner_env["gh_log"].exists()
        git_log = (
            runner_env["git_log"].read_text() if runner_env["git_log"].exists() else ""
        )
        assert "push" not in git_log

    def test_head_on_default_branch_pushes_dedicated_branch_never_default(
        self, runner_env
    ):
        """Commits on default branch must be pushed on a dedicated branch, never to default."""
        current_branch = subprocess.check_output(
            ["git", "branch", "--show-current"], cwd=runner_env["repo"], text=True
        ).strip()
        assert current_branch in ("master", "main")

        ok = runner_env["repo"] / "ai-dev" / "test.txt"
        ok.write_text("updated\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "."],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "update"],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )

        result = self._run_runner(
            runner_env,
            env_overrides={
                "OPEN_PR": "true",
                "HUMAN_APPROVED": "true",
                "ISSUE_NUMBER": "42",
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr
        git_log = runner_env["git_log"].read_text()
        assert "push -u origin swe-agent/issue-42-" in git_log
        assert "origin HEAD" not in git_log
        assert "origin HEAD:main" not in git_log
        assert "origin HEAD:master" not in git_log
        assert "origin main" not in git_log
        assert "origin master" not in git_log

        assert runner_env["gh_log"].exists()
        gh_log = runner_env["gh_log"].read_text()
        assert "pr create" in gh_log
        assert "--head swe-agent/issue-42-" in gh_log

    def test_detached_head_pushes_dedicated_branch_never_detached_head(
        self, runner_env
    ):
        """When HEAD is detached, it must push on a dedicated branch."""
        ok = runner_env["repo"] / "ai-dev" / "test.txt"
        ok.write_text("updated\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "."],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "update"],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )
        head_commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=runner_env["repo"], text=True
        ).strip()
        subprocess.run(
            ["git", "checkout", head_commit],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )

        result = self._run_runner(
            runner_env,
            env_overrides={
                "OPEN_PR": "true",
                "HUMAN_APPROVED": "true",
                "ISSUE_NUMBER": "77",
            },
        )
        assert result.returncode == 0, result.stdout + result.stderr
        git_log = runner_env["git_log"].read_text()
        assert "push -u origin swe-agent/issue-77-" in git_log
        assert "origin HEAD" not in git_log
        assert runner_env["gh_log"].exists()
        gh_log = runner_env["gh_log"].read_text()
        assert "--head swe-agent/issue-77-" in gh_log

    def test_push_failure_prevents_pr_creation(self, runner_env):
        """Failed git push must abort PR creation and not call gh pr create."""
        ok = runner_env["repo"] / "ai-dev" / "test.txt"
        ok.write_text("updated\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "."],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "update"],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )

        result = self._run_runner(
            runner_env,
            env_overrides={
                "OPEN_PR": "true",
                "HUMAN_APPROVED": "true",
                "MOCK_GIT_PUSH_FAIL": "true",
            },
        )
        assert result.returncode != 0
        assert "Failed to push branch" in (
            result.stdout + result.stderr
        ) or "ERROR:" in (result.stdout + result.stderr)
        assert not runner_env["gh_log"].exists()

    def test_missing_config_fails_loudly_without_empty_fallback(self, runner_env):
        """Missing /config/config.yaml and local fallback must fail loudly."""
        runner_env["config_file"].unlink()
        result = self._run_runner(runner_env)
        assert result.returncode != 0
        assert "Configuration file not found" in (result.stdout + result.stderr)

    def test_guardrails_pass_but_unapproved_blocks_pr(self, runner_env):
        # Allowlisted change
        ok = runner_env["repo"] / "ai-dev" / "test.txt"
        ok.write_text("updated\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "."],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "update"],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )

        result = self._run_runner(
            runner_env,
            env_overrides={
                "OPEN_PR": "true",
                "HUMAN_APPROVED": "false",
            },
        )
        assert result.returncode == 0
        assert "GUARDRAILS PASSED" in result.stdout
        assert "Human approval gate" in result.stdout
        assert not runner_env["gh_log"].exists()

    def test_guardrails_pass_and_open_pr_false_skips_pr(self, runner_env):
        # Allowlisted change
        ok = runner_env["repo"] / "ai-dev" / "test.txt"
        ok.write_text("updated\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "."],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "update"],
            cwd=runner_env["repo"],
            check=True,
            capture_output=True,
        )

        result = self._run_runner(
            runner_env,
            env_overrides={
                "OPEN_PR": "false",
                "HUMAN_APPROVED": "true",
            },
        )
        assert result.returncode == 0
        assert "GUARDRAILS PASSED" in result.stdout
        assert "Human approval gate" in result.stdout
        assert not runner_env["gh_log"].exists()
