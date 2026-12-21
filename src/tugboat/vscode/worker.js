"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vscode = require("vscode");

const root = path.dirname(__dirname);
const input = path.join(root, "request.json");
const output = path.join(root, "response.json");

function save(value) {
    fs.writeFileSync(output, JSON.stringify(value), { flag: "wx", mode: 0o600 });
}

function isolated() {
    const folders = vscode.workspace.workspaceFolders;
    return folders?.length === 1 && folders[0].uri.scheme === "file"
        && fs.realpathSync(folders[0].uri.fsPath) === path.join(root, "workspace")
        && !vscode.env.remoteName;
}

// Use one explicit message. No chat participant, conversation history, tool
// execution, workspace search or fallback model is available to this request.
async function review(vendor) {
    const raw = fs.readFileSync(input);
    const request = JSON.parse(raw);
    if (!isolated() || !vscode.env.sessionId || !(request.expiresAt > Date.now())) throw new Error("workspace or deadline");
    // A window reload must never dispatch the same invocation twice.
    fs.writeFileSync(path.join(root, "started"), request.invocation, { flag: "wx", mode: 0o600 });
    const models = await vscode.lm.selectChatModels({ vendor, id: request.model });
    if (models.length !== 1 || models[0].vendor !== vendor || models[0].id !== request.model) {
        throw new Error("model");
    }
    const model = models[0];
    const remaining = request.expiresAt - Date.now();
    if (!(remaining > 0) || !isolated()) throw new Error("expired or changed workspace");
    const source = new vscode.CancellationTokenSource();
    const timer = setTimeout(() => source.cancel(), remaining);
    try {
        const message = vscode.LanguageModelChatMessage.User(request.instructions + "\n\n" + request.packet);
        const response = await model.sendRequest([message], { tools: [] }, source.token);
        let text = "";
        let size = 0;
        const envelope = () => ({
            digest: crypto.createHash("sha256").update(raw).digest("hex"),
            session: vscode.env.sessionId, invocation: request.invocation,
            vendor: model.vendor, model: model.id, text
        });
        for await (const part of response.stream) {
            if (!(part instanceof vscode.LanguageModelTextPart)) throw new Error("unexpected response part");
            size += Buffer.byteLength(part.value);
            if (size > 1000000) throw new Error("size");
            text += part.value;
            // A timeout may kill the editor before it can confirm the turn.
            // Only a complete JSON message can be recovered as unsigned evidence.
            if (request.role === "reviewer" && text.trimEnd().endsWith("}") && isolated()) {
                try { JSON.parse(text); } catch { continue; }
                const staged = path.join(root, "partial.tmp");
                fs.writeFileSync(staged, JSON.stringify(envelope()), { flag: "wx", mode: 0o600 });
                fs.renameSync(staged, path.join(root, "partial.json"));
            }
        }
        if (source.token.isCancellationRequested || Date.now() >= request.expiresAt || !text.trim() || !isolated()) {
            throw new Error("incomplete");
        }
        save(envelope());
    } catch (error) {
        if (Date.now() >= request.expiresAt && isolated() && fs.existsSync(path.join(root, "partial.json"))) {
            save({ error: "timeout" });
        } else {
            throw error;
        }
    } finally {
        clearTimeout(timer);
        source.dispose();
    }
}

async function activate() {
    if (!isolated() || fs.existsSync(output)) return;
    try {
        const { role, model } = JSON.parse(fs.readFileSync(input, "utf8"));
        const consent = await vscode.window.showInformationMessage(
            "Send the committed diff and review evidence to GitHub Copilot?",
            { modal: true, detail: "Tugboat review · " + role + " · " + model }, "Run review"
        );
        if (consent !== "Run review") {
            save({ error: "cancelled" });
        } else {
            await review("copilot");
        }
    } catch {
        if (!fs.existsSync(output)) save({ error: "unverified" });
    }
    if (isolated() && !vscode.workspace.textDocuments.some(doc => doc.isDirty)) {
        await vscode.commands.executeCommand("workbench.action.closeWindow");
    }
}

module.exports = { activate, review };
