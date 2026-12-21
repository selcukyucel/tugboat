"""Scripted command-line hosts. Run only as a temporary child of a test supervisor."""

import json
import os
import sys
import tomllib
import uuid
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit


def option(name):
    return sys.argv[sys.argv.index(name) + 1]


def emit(**event):
    print(json.dumps(event), flush=True)


def receive(method):
    event = json.loads(input())
    assert event["method"] == method
    return event["params"]


def check_packet(packet):
    evidence = json.loads(packet)
    assert "+let authorised = true" in evidence["material"]["diff"]
    assert "team" not in evidence["scope"]
    assert "publisher-canary" not in packet


def codex(answer):
    folder = os.environ["CODEX_HOME"]
    assert Path(folder) == Path.cwd()
    assert os.environ["TUGBOAT_WORKER_KEY"] == "fixture"
    config = tomllib.loads(Path("config.toml").read_text())
    assert config["web_search"] == "disabled"
    receive("initialize")
    emit(id=1, result={})
    receive("initialized")
    start = receive("thread/start")
    assert start["ephemeral"] and start["sandbox"] == "read-only" and start["approvalPolicy"] == "never"
    assert start["cwd"] == folder and start["developerInstructions"]
    thread = str(uuid.uuid4())
    emit(id=2, result=dict(sandbox={"type": "readOnly", "networkAccess": False}, approvalPolicy="never",
                           instructionSources=[], modelProvider="tugboat", model=config["model"], cwd=folder,
                           thread=dict(id=thread, cwd=folder, ephemeral=True, turns=[])))
    request = receive("turn/start")
    assert request["threadId"] == thread and len(request["input"]) == 1
    check_packet(request["input"][0]["text"])
    turn = dict(id=str(uuid.uuid4()), status="inProgress", items=[])
    emit(id=3, result={"turn": turn})
    emit(method="turn/started", params=dict(threadId=thread, turn=turn))
    user = dict(id="input", type="userMessage", content=request["input"])
    reply = dict(id="output", type="agentMessage", text=json.dumps(answer), phase="final_answer")
    for item in (user, reply):
        for action in ("started", "completed"):
            emit(method="item/" + action, params=dict(threadId=thread, turnId=turn["id"], item=item))
    turn.update(status="completed", items=[user, reply])
    emit(method="turn/completed", params=dict(threadId=thread, turn=turn))


def copilot(rows, packet):
    assert os.environ["COPILOT_OFFLINE"] == "true"
    assert "--deny-tool=write" in sys.argv and "--deny-tool=shell" in sys.argv
    endpoint = urlsplit(os.environ["COPILOT_PROVIDER_BASE_URL"])
    assert endpoint.hostname == "127.0.0.1"
    definition = Path(".claude/agents", option("--agent") + ".md").read_text()
    messages = [dict(role="system", content=definition), dict(role="user", content=packet)]
    connection = HTTPConnection("127.0.0.1", endpoint.port, timeout=10)
    try:
        connection.request("POST", endpoint.path + "/chat/completions",
                           json.dumps(dict(model=option("--model"), messages=messages)))
        response = connection.getresponse()
        assert response.status == 200
        reply = json.loads(response.read())
    finally:
        connection.close()
    interaction = str(uuid.uuid4())
    for event in rows:
        data = event.get("data", {})
        if "interactionId" in data:
            data["interactionId"] = interaction
        if event["type"] == "user.message":
            data["content"] = packet
        if event["type"] == "assistant.message":
            data.update(content=reply["choices"][0]["message"]["content"], apiCallId=reply["id"])
        if event["type"] == "result":
            event["sessionId"] = option("--session-id")
        emit(**event)


def main():
    assert "publisher-canary" not in str((os.environ, sys.argv))
    assert "SSH_AUTH_SOCK" not in os.environ
    assert Path.cwd().is_relative_to(Path.home().resolve())
    fixture = json.loads(Path(__file__).with_suffix(".json").read_text())
    if sys.argv[1] == "app-server":
        codex(fixture)
        return
    packet = sys.stdin.read()
    check_packet(packet)
    if "--agent" in sys.argv:
        copilot(fixture, packet)
    else:
        assert os.environ["ANTHROPIC_API_KEY"] == "fixture"
        assert option("--tools") == "" and "--no-session-persistence" in sys.argv
        assert option("--system-prompt")
        for event in fixture:
            emit(**dict(event, session_id=option("--session-id")))


if __name__ == "__main__":
    main()
