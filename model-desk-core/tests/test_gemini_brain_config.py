"""Offline checks for the Gemini CLI brain entry generator and its launch contract.

Three layers, deliberately separated because they prove different things:

``GeneratorTests``
    The generated Gemini CLI ``settings.json`` payload, its refusal cases and the
    "never touch existing user configuration" guarantee.  Pure file/JSON work.

``LaunchContractTests``
    The generated argv is fed to the *real* ``brain_context.build_context`` (the
    same frozen context the brain MCP uses) to prove project scoping, the
    ``user_bound`` binding, the absence of ``host_verified`` and per-chat
    identity isolation.  No ``mcp`` package, socket or model is involved.

``ToolDiscoveryTests``
    Tool *discovery* must not start the workbench, call a model or dispatch.  The
    generator itself is checked to import no service module, and the settings
    payload is checked to contain no start-up or dispatch affordance.

Explicitly not covered here (reported as unverified, not as passing):
  * a real Gemini CLI process discovering these tools (CLI absent from PATH);
  * a real Gemini login and a real model turn;
  * native chat wake-up, which has no proven contract for Gemini CLI.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import brain_context
import gemini_brain_config as gemini


def _load_generator_module_ast_names():
    """Names imported by the generator, without executing any service import."""
    import ast
    source = (HERE / "gemini_brain_config.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                names.add(node.module.split(".")[0])
    return names


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.brain = self.root / "brain_mcp_server.py"
        self.brain.write_text("# fixture\n", encoding="utf-8")
        self.python = self.root / ("python.exe" if os.name == "nt" else "python")
        self.python.write_text("", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def generate(self, **overrides):
        kwargs = dict(output=str(self.root / "settings.json"), project=str(self.project),
                      python=str(self.python), brain_mcp_server=str(self.brain),
                      owner="gemini-main", session="chat-a")
        kwargs.update(overrides)
        return gemini.generate(**kwargs)

    def test_payload_is_one_project_scoped_stdio_entry(self):
        result = self.generate()
        self.assertTrue(result["ok"])
        payload = json.loads(Path(result["output"]).read_text(encoding="utf-8"))
        # Only mcpServers is emitted: no global settings are silently changed.
        self.assertEqual(set(payload), {"mcpServers"})
        self.assertEqual(set(payload["mcpServers"]), {"model-desk-brain"})
        entry = payload["mcpServers"]["model-desk-brain"]
        self.assertEqual(set(entry), {"command", "args", "cwd", "timeout", "trust", "includeTools"})
        self.assertEqual(entry["command"], str(self.python))
        # stdio transport: the existing host-neutral brain MCP, never a new server.
        self.assertEqual(entry["args"][0], str(self.brain))
        self.assertEqual(entry["cwd"], str(self.project.resolve()))
        # Default confirmation is preserved; no bypass flag anywhere.
        self.assertIs(entry["trust"], False)
        self.assertNotIn("--yolo", entry["args"])
        self.assertNotIn("--approval-mode", entry["args"])
        self.assertNotIn("--allowed-tools", entry["args"])

    def test_identity_flags_are_pinned_and_cannot_come_from_tool_arguments(self):
        result = self.generate()
        entry = json.loads(Path(result["output"]).read_text(encoding="utf-8"))["mcpServers"]["model-desk-brain"]
        args = entry["args"]

        def value_of(flag):
            return args[args.index(flag) + 1]

        self.assertEqual(value_of("--project"), str(self.project.resolve()))
        self.assertEqual(value_of("--host"), "gemini-cli")
        self.assertEqual(value_of("--owner"), "gemini-main")
        self.assertEqual(value_of("--role"), "brain")
        self.assertEqual(value_of("--session-binding"), "user_bound")
        self.assertEqual(value_of("--session-id"), "chat-a")
        self.assertEqual(value_of("--launcher"), "gemini-cli")
        # host_verified must never be claimed: there is no native handshake.
        self.assertNotIn("host_verified", args)

    def test_include_allowlist_matches_the_real_brain_tool_set(self):
        # Read the server's own declared names so the allowlist cannot drift.
        source = (HERE / "brain_mcp_server.py").read_text(encoding="utf-8")
        for name in gemini.BRAIN_TOOLS:
            self.assertIn(name, source, name)
        result = self.generate()
        entry = json.loads(Path(result["output"]).read_text(encoding="utf-8"))["mcpServers"]["model-desk-brain"]
        self.assertEqual(entry["includeTools"], list(gemini.BRAIN_TOOLS))
        # No credential, token or account field is ever emitted.
        text = json.dumps(entry).lower()
        for forbidden in ("apikey", "api_key", "token", "password", "secret", "oauth"):
            self.assertNotIn(forbidden, text)

    def test_refuses_to_overwrite_existing_output(self):
        self.generate()
        with self.assertRaises(FileExistsError):
            self.generate()
        # The first file is untouched by the refused second call.
        self.assertTrue((self.root / "settings.json").is_file())

    def test_refuses_missing_parent_and_record_directory_outputs(self):
        with self.assertRaises(gemini.ConfigError):
            self.generate(output=str(self.root / "missing" / "settings.json"))
        with self.assertRaises(gemini.ConfigError):
            self.generate(output=str(self.root / ".model-desk" / "settings.json"))

    def test_refuses_non_loopback_panel_url(self):
        for url in ("https://127.0.0.1:8765", "http://example.com", "http://user:pw@127.0.0.1:8765",
                    "http://127.0.0.1:8765/path"):
            with self.subTest(url=url):
                with self.assertRaises(gemini.ConfigError):
                    self.generate(panel_url=url)

    def test_refuses_relative_or_missing_inputs(self):
        with self.assertRaises(gemini.ConfigError):
            self.generate(project="relative/project")
        with self.assertRaises(gemini.ConfigError):
            self.generate(brain_mcp_server=str(self.root / "absent.py"))
        with self.assertRaises(gemini.ConfigError):
            self.generate(project=str(self.root / ".model-desk"))

    def test_refuses_underscore_server_alias(self):
        # Gemini CLI splits mcp_<alias>_<tool> on the first underscore.
        with self.assertRaises(gemini.ConfigError):
            self.generate(server_name="model_desk_brain")

    def test_refuses_session_without_an_explicit_chat_label(self):
        with self.assertRaises(gemini.ConfigError):
            self.generate(session="")
        with self.assertRaises(gemini.ConfigError):
            self.generate(session="chat\ninjected")

    def test_generator_writes_only_the_named_output(self):
        before = {p for p in self.root.rglob("*")}
        self.generate()
        after = {p for p in self.root.rglob("*")}
        self.assertEqual(after - before, {self.root / "settings.json"})

    def test_default_output_is_the_trusted_project_settings_file(self):
        expected = Path(gemini.default_output(str(self.project)))
        self.assertEqual(expected, self.project.resolve() / ".gemini" / "settings.json")
        # The default location creates the project's own .gemini directory.
        result = self.generate(output=str(expected), create_parent=True)
        self.assertTrue(Path(result["output"]).is_file())
        self.assertTrue((self.project.resolve() / ".gemini").is_dir())
        # An explicit --output never invents a directory for the caller.
        with self.assertRaises(gemini.ConfigError):
            self.generate(output=str(self.root / "nowhere" / "settings.json"))

    def test_default_directory_creation_stays_inside_the_project(self):
        # A .gemini directory that is not the project's own child is refused, so
        # the implicit mkdir cannot be redirected outside the trusted project.
        outside = self.root / "outside" / ".gemini"
        outside.mkdir(parents=True)
        with self.assertRaises(gemini.ConfigError):
            self.generate(output=str(outside / "settings.json"), create_parent=True)

    def test_merge_preserves_every_other_setting(self):
        output = self.root / "settings.json"
        original = {
            "ui": {"theme": "GitHub"},
            "model": {"name": "gemini-2.5-pro"},
            "mcpServers": {
                "someone-else": {"command": "node", "args": ["keep-me.js"]},
            },
            "tools": {"sandbox": "docker"},
        }
        output.write_text(json.dumps(original, indent=2), encoding="utf-8")
        result = self.generate(output=str(output), merge=True)
        self.assertTrue(result["merged"])
        self.assertEqual(result["preservedKeys"], ["model", "tools", "ui"])
        merged = json.loads(output.read_text(encoding="utf-8"))
        # Untouched keys and untouched sibling servers survive verbatim.
        self.assertEqual(merged["ui"], original["ui"])
        self.assertEqual(merged["model"], original["model"])
        self.assertEqual(merged["tools"], original["tools"])
        self.assertEqual(merged["mcpServers"]["someone-else"], original["mcpServers"]["someone-else"])
        # Only our own entry was added.
        self.assertEqual(set(merged["mcpServers"]), {"someone-else", "model-desk-brain"})
        self.assertIs(merged["mcpServers"]["model-desk-brain"]["trust"], False)

    def test_merge_refuses_a_malformed_or_wrong_shape_file(self):
        output = self.root / "settings.json"
        # Includes valid JSON that is not an object, which used to reach set()
        # and raise an unhandled TypeError before validation.
        bodies = (
            "{not json",
            "null",
            "[]",
            "[{\"ui\": {}}]",
            '"a string"',
            "42",
            "true",
            '{"mcpServers": []}',
            '{"mcpServers": {"model-desk-brain": 5}}',
        )
        for body in bodies:
            with self.subTest(body=body):
                output.write_text(body, encoding="utf-8")
                # A ConfigError, never a TypeError leaking out of the merge.
                with self.assertRaises(gemini.ConfigError):
                    self.generate(output=str(output), merge=True)
                # The refused file is left exactly as it was.
                self.assertEqual(output.read_text(encoding="utf-8"), body)

    def test_merge_replaces_only_our_previous_entry_on_repeat(self):
        output = self.root / "settings.json"
        self.generate(output=str(output))
        first = json.loads(output.read_text(encoding="utf-8"))
        # A second run with a different chat label must update our entry only.
        result = self.generate(output=str(output), session="chat-b", merge=True)
        self.assertEqual(result["sessionId"], "chat-b")
        second = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(set(second), {"mcpServers"})
        args = second["mcpServers"]["model-desk-brain"]["args"]
        self.assertEqual(args[args.index("--session-id") + 1], "chat-b")
        self.assertNotEqual(first["mcpServers"]["model-desk-brain"]["args"],
                            second["mcpServers"]["model-desk-brain"]["args"])


class LaunchContractTests(unittest.TestCase):
    """Feed the generated argv to the real frozen brain context."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.brain = self.root / "brain_mcp_server.py"
        self.brain.write_text("# fixture\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def context_from_settings(self, *, session="chat-a", owner="gemini-main", project=None):
        payload = gemini.build_settings(
            project=str(project or self.project), python=sys.executable,
            brain_mcp_server=str(self.brain), owner=owner, session=session)
        entry = payload["mcpServers"]["model-desk-brain"]
        # args[0] is the MCP server script; the flags start after it.
        argv = list(entry["args"][1:])
        # Parse exactly as brain_mcp_server.parse_args would, then build the same
        # frozen context the MCP server builds.
        parser = argparse.ArgumentParser()
        for flag in ("--project", "--host", "--owner", "--role", "--session-binding",
                     "--session-id", "--launcher", "--panel-url"):
            parser.add_argument(flag, required=(flag in {"--project", "--host", "--owner", "--role"}))
        parser.add_argument("--native-session-id", default=None)
        parser.add_argument("--host-version", default=None)
        parser.add_argument("--model", default=None)
        parsed = parser.parse_args(argv)
        return brain_context.build_context(
            project=parsed.project, host=parsed.host, owner=parsed.owner, role=parsed.role,
            host_version=parsed.host_version, model=parsed.model,
            native_session=parsed.native_session_id,
            operator_session=parsed.session_id, session_binding=parsed.session_binding,
            launcher=parsed.launcher)

    def test_context_is_project_scoped_and_user_bound_not_host_verified(self):
        context = self.context_from_settings()
        public = context.public()
        self.assertEqual(public["host"]["id"], "gemini-cli")
        self.assertEqual(public["project"], str(self.project.resolve()))
        self.assertEqual(public["session"]["binding"], "user_bound")
        self.assertIs(public["session"]["verified"], False)
        self.assertIs(public["session"]["operator_bound"], True)
        self.assertEqual(public["session"]["native"]["state"], "unknown")
        self.assertTrue(public["mutations_allowed"])

    def test_two_chats_in_one_project_do_not_share_a_responsibility_binding(self):
        first = self.context_from_settings(session="chat-a")
        second = self.context_from_settings(session="chat-b")
        self.assertNotEqual(first.binding_key, second.binding_key)
        self.assertNotEqual(first.session_reference, second.session_reference)
        # A distinct owner is also distinct even with the same chat label.
        third = self.context_from_settings(session="chat-a", owner="gemini-other")
        self.assertNotEqual(first.binding_key, third.binding_key)

    def test_two_projects_are_isolated_even_for_the_same_chat(self):
        other = self.root / "other-project"
        other.mkdir()
        first = self.context_from_settings()
        second = self.context_from_settings(project=other)
        self.assertNotEqual(first.binding_key, second.binding_key)
        self.assertNotEqual(first.project_key, second.project_key)

    def test_session_id_derivation_is_stable_and_collision_resistant(self):
        self.assertEqual(gemini.derive_session_id("chat-a"), "chat-a")
        # Non-identifier labels are hashed, and stay deterministic.
        hashed = gemini.derive_session_id("我的 聊天 / 1")
        self.assertEqual(hashed, gemini.derive_session_id("我的 聊天 / 1"))
        self.assertRegex(hashed, r"^gemini-[0-9a-f]{24}$")
        self.assertNotEqual(gemini.derive_session_id("chat-a"), gemini.derive_session_id("chat-b"))
        # Case-different labels must not collapse onto one binding.
        self.assertNotEqual(gemini.derive_session_id("chat-a"), gemini.derive_session_id("Chat-A"))


class ToolDiscoveryTests(unittest.TestCase):
    def test_generator_imports_no_service_module(self):
        names = _load_generator_module_ast_names()
        for forbidden in ("brain_gateway", "brain_transport", "panel_server", "panel_service",
                          "workflow_settings", "model_registry", "dispatch_task", "mcp"):
            self.assertNotIn(forbidden, names, forbidden)

    def test_generated_settings_contain_no_startup_or_dispatch_affordance(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        project = root / "project"
        project.mkdir()
        brain = root / "brain_mcp_server.py"
        brain.write_text("# fixture\n", encoding="utf-8")
        payload = gemini.build_settings(project=str(project), python=sys.executable,
                                        brain_mcp_server=str(brain), owner="gemini-main",
                                        session="chat-a")
        text = json.dumps(payload, ensure_ascii=False)
        # No service-start permission, no model, no dispatch at discovery time.
        self.assertNotIn("--allow-service-start", text)
        self.assertNotIn("--model", text)
        # The only occurrence of a dispatch tool is the allowlist entry itself;
        # nothing in the launch configuration dispatches a task.
        entry = payload["mcpServers"]["model-desk-brain"]
        self.assertNotIn("request_id", text)
        self.assertNotIn("prompt", text)
        # No remote transport: this is a local stdio server only.
        self.assertNotIn("url", entry)
        self.assertNotIn("httpUrl", entry)
        self.assertNotIn("headers", entry)


if __name__ == "__main__":
    unittest.main(verbosity=2)
