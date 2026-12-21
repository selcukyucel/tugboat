"use strict";

const assert = require("node:assert/strict");
const vscode = require("vscode");
const worker = require("./worker.js");
const request = require("../request.json");
const answer = require("./fixture.json");

exports.run = async () => {
    let calls = 0;
    const provider = {
        provideLanguageModelChatInformation() {
            return [{ id: "tugmodel", name: "Tug Test", family: "tug", version: "1",
                maxInputTokens: 120000, maxOutputTokens: 8192,
                capabilities: { toolCalling: false, imageInput: false } }];
        },
        provideTokenCount() { return 20; },
        provideLanguageModelChatResponse(model, messages, options, progress) {
            calls++;
            assert.equal(model.id, "tugmodel");
            assert.equal(messages.length, 1);
            assert.equal(messages[0].role, vscode.LanguageModelChatMessageRole.User);
            assert.equal(messages[0].content.map(p => p.value).join(""), request.instructions + "\n\n" + request.packet);
            assert.ok(request.packet.includes("+let authorised = true"));
            assert.deepEqual(options.tools, []);
            const text = JSON.stringify(answer);
            progress.report(new vscode.LanguageModelTextPart(text.slice(0, 5)));
            progress.report(new vscode.LanguageModelTextPart(text.slice(5)));
        }
    };
    const registration = vscode.lm.registerLanguageModelChatProvider("tugfixture", provider);
    try {
        await worker.review("tugfixture");
        assert.equal(calls, 1);
    } finally {
        registration.dispose();
    }
};
