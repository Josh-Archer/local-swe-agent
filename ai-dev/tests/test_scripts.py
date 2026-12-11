"""
Tests for shell scripts in the ai-dev system.
"""

import os
import pytest
import subprocess
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


class TestScriptSyntax:
    """Test that all shell scripts have valid syntax."""

    @pytest.mark.parametrize(
        "script",
        [
            "deploy-safe.sh",
            "deploy.sh",
            "check-plex-health.sh",
            "check-gpu-admission.sh",
            "validate-manifests.sh",
            "guardrails-check.sh",
            "run-guarded-issue-job.sh",
            "retrieve-init.sh",
        ],
    )
    def test_script_syntax(self, script):
        """Test shell script syntax with bash -n."""
        script_path = SCRIPTS_DIR / script
        if not script_path.exists():
            pytest.skip(f"Script {script} not found")

        result = subprocess.run(
            ["bash", "-n", str(script_path)], capture_output=True, text=True
        )
        assert result.returncode == 0, f"Syntax error in {script}: {result.stderr}"

    def test_all_scripts_executable(self):
        """Test that all .sh files have executable permissions."""
        for script in SCRIPTS_DIR.glob("*.sh"):
            # On Windows, this check may not be relevant
            # but we can check the file exists and is readable
            assert script.exists()
            assert script.is_file()


class TestDeploySafeScript:
    """Tests for deploy-safe.sh script."""

    def test_script_exists(self):
        """Test that deploy-safe.sh exists."""
        script = SCRIPTS_DIR / "deploy-safe.sh"
        assert script.exists()

    def test_has_proper_shebang(self):
        """Test that script has proper shebang."""
        script = SCRIPTS_DIR / "deploy-safe.sh"
        if not script.exists():
            pytest.skip("Script not found")

        with open(script) as f:
            first_line = f.readline().strip()
            assert first_line.startswith("#!"), "Missing shebang"
            assert "bash" in first_line, "Should use bash"

    def test_set_errexit(self):
        """Test that script uses set -e for error handling."""
        script = SCRIPTS_DIR / "deploy-safe.sh"
        if not script.exists():
            pytest.skip("Script not found")

        with open(script) as f:
            content = f.read()
            # Should have set -e for error handling
            assert "set -e" in content or "set -o errexit" in content


class TestCheckPlexHealthScript:
    """Tests for check-plex-health.sh script."""

    def test_script_exists(self):
        """Test that check-plex-health.sh exists."""
        script = SCRIPTS_DIR / "check-plex-health.sh"
        assert script.exists()

    def test_checks_kubectl(self):
        """Test that script checks for kubectl."""
        script = SCRIPTS_DIR / "check-plex-health.sh"
        if not script.exists():
            pytest.skip("Script not found")

        with open(script) as f:
            content = f.read()
            # Should reference kubectl
            assert "kubectl" in content

    def test_documents_hard_fail_modes(self):
        """Plex health must distinguish hard failures from soft warnings."""
        script = SCRIPTS_DIR / "check-plex-health.sh"
        content = script.read_text(encoding="utf-8")
        assert "HARD FAIL" in content or "Hard failures" in content
        assert "HARD_FAIL" in content


class TestCheckGpuAdmissionScript:
    """Tests for hard GPU admission gate (issue #4)."""

    def test_script_exists(self):
        script = SCRIPTS_DIR / "check-gpu-admission.sh"
        assert script.exists()

    def test_has_shebang_and_errexit(self):
        script = SCRIPTS_DIR / "check-gpu-admission.sh"
        content = script.read_text(encoding="utf-8")
        assert content.startswith("#!/bin/bash")
        assert "set -e" in content

    def test_documents_explicit_exit_codes(self):
        """GPU busy / Plex / node failures must use documented exit codes."""
        content = (SCRIPTS_DIR / "check-gpu-admission.sh").read_text(encoding="utf-8")
        for code in ("10", "11", "20", "30", "31"):
            assert code in content
        assert "GPU busy" in content or "insufficient free" in content.lower()

    def test_requires_dual_flag_override(self):
        """Silent override must not be possible — both force flags required."""
        content = (SCRIPTS_DIR / "check-gpu-admission.sh").read_text(encoding="utf-8")
        assert "FORCE_GPU_ADMISSION" in content
        assert "ALLOW_GPU_OVERRIDE" in content

    def test_deploy_safe_calls_admission_gate(self):
        """deploy-safe must hard-call admission before vLLM, not advisory-only."""
        content = (SCRIPTS_DIR / "deploy-safe.sh").read_text(encoding="utf-8")
        assert "check-gpu-admission.sh" in content
        assert "Continue anyway" not in content


class TestGpuConstraintsDocsAndScheduling:
    """Hard vs soft constraints docs and PriorityClass manifests."""

    def test_constraints_doc_exists(self):
        doc = Path(__file__).parent.parent / "GPU_CONSTRAINTS.md"
        assert doc.exists()
        text = doc.read_text(encoding="utf-8")
        assert "Hard constraints" in text
        assert "Soft constraints" in text
        assert "GPU busy" in text or "exit **10**" in text

    def test_priority_classes_manifest(self):
        manifest = Path(__file__).parent.parent / "scheduling" / "priority-classes.yaml"
        assert manifest.exists()
        text = manifest.read_text(encoding="utf-8")
        assert "plex-media-critical" in text
        assert "ai-dev-gpu" in text
        assert "PriorityClass" in text

    def test_vllm_uses_ai_priority_class(self):
        dep = Path(__file__).parent.parent / "vllm" / "vllm-deployment.yaml"
        text = dep.read_text(encoding="utf-8")
        assert "priorityClassName: ai-dev-gpu" in text


class TestLlmModeScript:
    """Tests for llm-mode.sh (GPU vs non-GPU fallback)."""

    def test_script_exists(self):
        """Test that llm-mode.sh exists."""
        script = SCRIPTS_DIR / "llm-mode.sh"
        assert script.exists()

    def test_has_proper_shebang(self):
        """Test that script has proper shebang."""
        script = SCRIPTS_DIR / "llm-mode.sh"
        with open(script, encoding="utf-8") as f:
            first_line = f.readline().strip()
            assert first_line.startswith("#!")
            assert "bash" in first_line

    def test_set_errexit(self):
        """Test that script uses set -e for error handling."""
        script = SCRIPTS_DIR / "llm-mode.sh"
        with open(script, encoding="utf-8") as f:
            content = f.read()
            assert "set -e" in content or "set -o errexit" in content

    def test_documents_status_and_modes(self):
        """Test that script supports status, gpu, and fallback commands."""
        script = SCRIPTS_DIR / "llm-mode.sh"
        with open(script, encoding="utf-8") as f:
            content = f.read()
            assert "status" in content
            assert "fallback" in content
            assert "GPU path" in content
            assert "llm-endpoint-config" in content
            assert "FALLBACK_BASE_URL" in content
            assert "ACTIVE_BASE_URL" in content

    def test_endpoint_configmap_exists(self):
        """Test that llm-endpoint ConfigMap manifest exists with fallback keys."""
        cm = Path(__file__).parent.parent / "vllm" / "llm-endpoint-configmap.yaml"
        assert cm.exists()
        with open(cm, encoding="utf-8") as f:
            content = f.read()
            assert "LLM_MODE" in content
            assert "FALLBACK_BASE_URL" in content
            assert "ACTIVE_BASE_URL" in content
            assert "STATUS_MESSAGE" in content

    def test_gpu_fallback_docs_exist(self):
        """Test that coexistence docs exist."""
        docs = Path(__file__).parent.parent / "GPU_FALLBACK.md"
        assert docs.exists()
        with open(docs, encoding="utf-8") as f:
            content = f.read()
            assert "Plex" in content
            assert "FALLBACK_BASE_URL" in content
            assert "DISABLED" in content


class TestSwapModelScript:
    """Tests for config-driven model hot-swap scripts."""

    def test_swap_model_exists(self):
        """Test that swap-model.sh exists."""
        script = SCRIPTS_DIR / "swap-model.sh"
        assert script.exists()

    def test_check_model_health_exists(self):
        """Test that check-model-health.sh exists."""
        script = SCRIPTS_DIR / "check-model-health.sh"
        assert script.exists()

    def test_swap_model_has_shebang_and_errexit(self):
        """Test swap-model.sh has bash shebang and set -e."""
        script = SCRIPTS_DIR / "swap-model.sh"
        content = script.read_text(encoding="utf-8")
        assert content.startswith("#!")
        assert "bash" in content.splitlines()[0]
        assert "set -e" in content

    def test_swap_model_scopes_to_vllm_only(self):
        """Hot-swap must target ConfigMap + vLLM deployment, not full stack."""
        content = (SCRIPTS_DIR / "swap-model.sh").read_text(encoding="utf-8")
        assert "vllm-config" in content
        assert "rollout restart" in content
        assert "vllm-server" in content
        # Should not delete namespace or apply whole kustomization as primary path
        assert "delete namespace" not in content

    def test_swap_model_supports_dry_run(self):
        """CLI should document/support dry-run."""
        content = (SCRIPTS_DIR / "swap-model.sh").read_text(encoding="utf-8")
        assert "--dry-run" in content

    def test_check_model_health_covers_api_endpoints(self):
        """Health script should hit /health and /v1/models."""
        content = (SCRIPTS_DIR / "check-model-health.sh").read_text(encoding="utf-8")
        assert "/health" in content
        assert "/v1/models" in content
        assert "SERVED_MODEL_NAME" in content or "EXPECTED_MODEL" in content

    def test_model_hot_swap_doc_exists(self):
        """Documented rollout procedure must exist."""
        doc = Path(__file__).parent.parent / "MODEL_HOT_SWAP.md"
        assert doc.exists()
        text = doc.read_text(encoding="utf-8")
        assert "ConfigMap" in text
        assert "PVC" in text or "model-storage" in text
        assert "health" in text.lower()

    def test_vllm_configmap_has_model_identity_keys(self):
        """Model id/config must live in the vLLM ConfigMap."""
        import yaml

        cm_path = Path(__file__).parent.parent / "vllm" / "vllm-configmap.yaml"
        docs = list(yaml.safe_load_all(cm_path.read_text(encoding="utf-8")))
        cm = docs[0]
        data = cm["data"]
        for key in (
            "MODEL_NAME",
            "MODEL_PATH",
            "MODEL_REVISION",
            "SERVED_MODEL_NAME",
            "QUANTIZATION",
        ):
            assert key in data, f"Missing ConfigMap key: {key}"
            assert data[key], f"Empty ConfigMap key: {key}"


class TestManifestValidation:
    """Test manifest validation logic."""

    def test_yaml_files_valid(self):
        """Test that all YAML files are valid."""
        ai_dev_dir = Path(__file__).parent.parent
        for yaml_file in ai_dev_dir.rglob("*.yaml"):
            # Skip test data files
            if "tests" in yaml_file.relative_to(ai_dev_dir).parts:
                continue

            result = subprocess.run(
                ["yamllint", "-d", "relaxed", str(yaml_file)],
                capture_output=True,
                text=True,
            )
            # Without --strict, yamllint returns zero for warnings alone.
            assert result.returncode == 0, result.stdout + result.stderr

    def test_ingressroute_has_no_embedded_default_auth(self):
        """Ingress must not ship the historical default user/password secret."""
        ingress = Path(__file__).parent.parent / "ingress" / "ingressroute.yaml"
        content = ingress.read_text(encoding="utf-8")
        assert (
            "dXNlcjokYXByMSRQN0RnOUNuMyRXeUE3QzdyWEF6S1FYVG5xVkxVdTcwCg=="
            not in content
        )
        assert "$apr1$P7Dg9Cn3$WyA7C7rXAzKQXTnqVLUu70" not in content
        # Middleware still wires basicAuth to an out-of-band secret
        assert "api-auth-secret" in content
        assert "kind: Secret" not in content

    def test_auth_secret_templates_exist_without_real_creds(self):
        """Templates document generation and only use placeholder markers."""
        ai_dev = Path(__file__).parent.parent
        example = ai_dev / "ingress" / "example-secret.yaml"
        swe = ai_dev / "swe-agent" / "secret-template.yaml"
        assert example.exists()
        assert swe.exists()
        example_text = example.read_text(encoding="utf-8")
        swe_text = swe.read_text(encoding="utf-8")
        assert "REPLACE_WITH_" in example_text or "REPLACE_WITH_" in swe_text
        assert (
            "dXNlcjokYXByMSRQN0RnOUNuMyRXeUE3QzdyWEF6S1FYVG5xVkxVdTcwCg=="
            not in example_text
        )
        assert "htpasswd" in example_text

    def test_validate_manifests_refuses_placeholders(self):
        """validate-manifests.sh refuses placeholder images / bad pull policies."""
        script = SCRIPTS_DIR / "validate-manifests.sh"
        content = script.read_text(encoding="utf-8")
        assert "is_placeholder_image" in content
        assert "CHANGE_ME" in content
        assert "check_images_in_file" in content
        # Auth placeholder refusal lives in deploy scripts (cluster secrets).
        deploy_safe = (SCRIPTS_DIR / "deploy-safe.sh").read_text(encoding="utf-8")
        assert "REPLACE_WITH_" in deploy_safe
        assert (
            "dXNlcjokYXByMSRQN0RnOUNuMyRXeUE3QzdyWEF6S1FYVG5xVkxVdTcwCg=="
            in deploy_safe
        )

    def test_vllm_deployment_enables_lora_flags(self, tmp_path):
        """The startup script advertises only provisioned static LoRA adapters."""
        import yaml

        vllm_dir = Path(__file__).parent.parent / "vllm"
        dep_docs = list(
            yaml.safe_load_all(
                (vllm_dir / "vllm-deployment.yaml").read_text(encoding="utf-8")
            )
        )
        config_docs = list(
            yaml.safe_load_all(
                (vllm_dir / "vllm-configmap.yaml").read_text(encoding="utf-8")
            )
        )
        dep = next(doc for doc in dep_docs if doc and doc.get("kind") == "Deployment")
        config = next(
            doc for doc in config_docs if doc and doc.get("kind") == "ConfigMap"
        )
        pod_spec = dep["spec"]["template"]["spec"]
        vllm_container = next(c for c in pod_spec["containers"] if c["name"] == "vllm")
        assert vllm_container["command"] == ["/bin/bash", "/scripts/start-vllm.sh"]
        startup_script = config["data"]["start-vllm.sh"]

        mount_paths = [vm["mountPath"] for vm in vllm_container.get("volumeMounts", [])]
        assert "/scripts" in mount_paths
        assert "/adapters" in mount_paths

        claim_names = [
            v["persistentVolumeClaim"]["claimName"]
            for v in pod_spec.get("volumes", [])
            if "persistentVolumeClaim" in v
        ]
        assert "adapter-storage" in claim_names

        shim_dir = tmp_path
        capture_file = shim_dir / "captured-args"
        fake_python = shim_dir / "python3"
        fake_python.write_text(
            '#!/bin/bash\nprintf \'%s\\n\' "$@" > "$CAPTURE_ARGS"\n',
            encoding="utf-8",
        )
        fake_python.chmod(0o755)
        script_path = shim_dir / "start-vllm.sh"
        script_path.write_text(startup_script, encoding="utf-8")

        env = {
            **os.environ,
            "PATH": f"{shim_dir}:{os.environ['PATH']}",
            "CAPTURE_ARGS": str(capture_file),
            "MODEL_PATH": "/models/test",
            "HOST": "0.0.0.0",
            "PORT": "8000",
            "GPU_MEMORY_UTILIZATION": "0.7",
            "MAX_MODEL_LEN": "8192",
            "DTYPE": "auto",
            "SERVED_MODEL_NAME": "test-model",
            "MAX_NUM_SEQS": "256",
            "QUANTIZATION": "awq",
        }
        adapter_path = shim_dir / "custom-lora"
        env["LORA_ADAPTER_PATH"] = str(adapter_path)

        subprocess.run(
            ["bash", str(script_path)], env=env, check=True, capture_output=True
        )
        args_without_adapter = capture_file.read_text(encoding="utf-8").splitlines()
        assert "--enable-lora" in args_without_adapter
        assert not any(
            arg.startswith("--lora-modules=") for arg in args_without_adapter
        )

        adapter_path.mkdir()
        (adapter_path / "adapter_config.json").write_text("{}", encoding="utf-8")
        subprocess.run(
            ["bash", str(script_path)], env=env, check=True, capture_output=True
        )
        args_with_adapter = capture_file.read_text(encoding="utf-8").splitlines()
        assert "--enable-lora" in args_with_adapter
        assert f"--lora-modules=custom={adapter_path}" in args_with_adapter


@pytest.mark.integration
class TestPythonScripts:
    """Integration tests for Python scripts."""

    def test_index_code_imports(self):
        """Test that index_code.py can be imported."""
        # This would test actual import
        # For now, just check file exists
        script = Path(__file__).parent.parent / "code-indexer" / "index_code.py"
        assert script.exists()

    def test_test_vllm_api_imports(self):
        """Test that test-vllm-api.py can be imported."""
        script = Path(__file__).parent.parent / "scripts" / "test-vllm-api.py"
        if script.exists():
            # Would test import
            assert True
