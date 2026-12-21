// Local VS Code API substitute. Only Node and the packaged worker run.
"use strict";

const assert = require("node:assert/strict");
const request = require("../request.json");
assert.ok(!JSON.stringify([process.env, process.argv, request]).includes("publisher-canary"));
assert.equal(process.env.SSH_AUTH_SOCK, undefined);
const { scenario, answer } = require("../fixture.json");
const workspace = { workspaceFolders: [{ uri: { scheme: "file", fsPath: require("node:path").resolve(__dirname, "../workspace") } }], textDocuments: [] };
let calls = 0;

class TextPart {
    constructor(value) { this.value = value; }
}

const model = {
    vendor: "copilot",
    id: request.model,
    async sendRequest(messages, options, token) {
        calls++;
        assert.deepEqual(messages, [{ role: "user", content: request.instructions + "\n\n" + request.packet }]);
        assert.deepEqual(options, { tools: [] });
        if (scenario === "tool") return { stream: [{ name: "write" }] };
        if (scenario === "oversize") return { stream: [new TextPart("x".repeat(1000001))] };
        if (scenario === "cancelled") token.isCancellationRequested = true;
        if (scenario === "changed") workspace.workspaceFolders = [];
        const text = JSON.stringify(answer);
        if (scenario === "deadline") {
            async function* delayed() {
                yield new TextPart(text);
                Date.now = () => request.expiresAt + 1;
                throw new Error("timed out");
            }
            return { stream: delayed() };
        }
        return { stream: [new TextPart(text.slice(0, 4)), new TextPart(text.slice(4))] };
    }
};

module.exports = {
    workspace,
    env: { sessionId: require("node:crypto").randomUUID() },
    LanguageModelTextPart: TextPart,
    LanguageModelChatMessage: { User: content => ({ role: "user", content }) },
    CancellationTokenSource: class {
        token = { isCancellationRequested: false };
        cancel() { this.token.isCancellationRequested = true; }
        dispose() {}
    },
    window: { showInformationMessage: async () => scenario === "declined" ? undefined : "Run review" },
    commands: { executeCommand: async command => assert.equal(command, "workbench.action.closeWindow") },
    lm: {
        async selectChatModels(selector) {
            assert.deepEqual(selector, { vendor: "copilot", id: request.model });
            if (scenario === "wrong") return [{ ...model, id: "other" }];
            if (scenario === "multiple") return [model, model];
            return [model];
        }
    }
};

if (require.main === module) {
    const worker = require("../extension/worker.js");
    worker.activate().then(() => {
        const beforeDispatch = ["declined", "wrong", "multiple", "expired", "repeated"];
        assert.equal(calls, beforeDispatch.includes(scenario) ? 0 : 1);
    });
}
