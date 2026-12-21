"""Run production supervisors with scripted executables and disposable signing keys."""

import json
import shlex
import sys
from pathlib import Path

from tugboat import claudereview, codexreview, copilotreview
import test_claudereview
import test_copilotreview
from worker_flow import WorkerCase


class OfflineWorkers(WorkerCase):
    definition = ".claude/agents/{role}.md"

    def worker(self, implementer, actors):
        self.binary = self.tmp / "scripted-cli"
        script = self.binary.with_suffix(".py")
        script.write_bytes(Path(__file__).with_name("offline_cli.py").read_bytes())
        command = shlex.join([sys.executable, "-I", str(script)])
        self.binary.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
        self.binary.chmod(0o700)
        args = self.binary, self.ios, implementer, actors
        if self.surface == "codex":
            return codexreview.Supervisor(*args, model="fixture")
        if self.surface == "claude-code":
            return claudereview.Supervisor(*args)
        return copilotreview.Supervisor(*args, model="fixture", complete=self.complete)

    def complete(self, **request):
        self.assertEqual(request["model"], "fixture")
        self.assertEqual(request["api_key"], self.api_key)
        self.assertIn("+let authorised = true", request["packet"])
        return self.response

    def answer(self, answer):
        if self.surface == "claude-code":
            answer = test_claudereview.events("pending", answer)
        elif self.surface == "copilot-cli":
            self.response = answer
            answer = test_copilotreview.events()
        self.binary.with_suffix(".json").write_text(json.dumps(answer))

    def test_codex(self):
        self.surface = "codex"
        self.definition = ".codex/agents/{role}.toml"
        self.check_signed_reviews()

    def test_claude(self):
        self.surface = "claude-code"
        self.check_signed_reviews()

    def test_copilot(self):
        self.surface = "copilot-cli"
        self.check_signed_reviews()
