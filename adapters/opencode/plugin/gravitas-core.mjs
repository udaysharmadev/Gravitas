/**
 * Gravitas enforcement shim for OpenCode.
 *
 * Maps OpenCode tool calls onto the normalized Gravitas action model and
 * asks `gravitas guard` (Python policy engine) for a decision. Denials
 * throw, which blocks the tool call. There is no "ask" channel in
 * tool.execute.before, so force_ask resolves to a hard deny here -- a
 * documented, deliberate difference from Antigravity.
 *
 * Host entrypoints keep V1 and V2 payload parsing separate. The V1 contract
 * is pinned by the @opencode-ai/plugin 1.18.23 fixture; V2's event fields are
 * pinned by @opencode/plugin 2.2.5 source-derived fixtures. Both share this
 * fail-closed policy and evidence implementation.
 *
 * Failure policy (fail-closed): when protection is enabled, an unreachable
 * guard binary, timeout, nonzero exit, unparseable output, or unknown
 * verdict DENIES the call. Read-only tools with explicit empty args are
 * still evaluated by the guard; mutating tools (bash/edit/write/apply_patch)
 * with missing arguments are denied locally without consulting the guard.
 * The shim never shells to itself (it invokes `gravitas guard` only).
 *
 * Path identity: file paths are forwarded verbatim and canonicalized by
 * the guard (realpath + volume-aware case/Unicode folding, see
 * canonical_path/path_key in gravitas_action.py). Do not normalize here:
 * a lexical `..` collapse ignores symlinks, and NFC/lowercase folding
 * names a different file on Linux, so either would let an out-of-scope
 * write look in-scope.
 *
 * Requires the `gravitas-agent-runtime` distribution (CLI: `gravitas`)
 * and Python 3.9+ on PATH.
 */

import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  appendFileSync, chmodSync, closeSync, constants, fchmodSync, fstatSync,
  fsyncSync, lstatSync, mkdirSync, openSync, readFileSync, writeSync,
} from "node:fs";
import { dirname, join, resolve } from "node:path";
import { isDeepStrictEqual } from "node:util";

const SUPPORTED_TOOLS = new Set(["read", "edit", "write", "apply_patch", "bash", "grep", "glob", "list"]);
const MUTATING_TOOLS = new Set(["bash", "edit", "write", "apply_patch"]);
const READ_EVIDENCE_TOOLS = new Set(["read"]);
const SESSION_ID_KEYS = ["sessionID", "sessionId", "session_id"];
const MAX_PENDING_READS = 256;

function hookSessionID(input, hookName) {
  const values = SESSION_ID_KEYS
    .filter((key) => input?.[key] !== undefined && input?.[key] !== null)
    .map((key) => input[key]);
  if (values.some((value) => typeof value !== "string")) {
    throw new Error(`[gravitas] unsupported OpenCode V1 ${hookName} payload: session id must be a string`);
  }
  const nonempty = values.filter((value) => value.trim());
  if (new Set(nonempty).size > 1) {
    throw new Error(`[gravitas] ambiguous OpenCode V1 ${hookName} payload: conflicting session id fields`);
  }
  return nonempty[0] || "";
}

function hookArgs(input, output, hookName) {
  const inputArgs = input?.args;
  const outputArgs = output?.args;
  const present = [inputArgs, outputArgs].filter((value) => value !== undefined && value !== null);
  if (present.some((value) => typeof value !== "object" || Array.isArray(value))) {
    throw new Error(`[gravitas] unsupported OpenCode V1 ${hookName} payload: args must be an object`);
  }
  if (present.length === 0) {
    throw new Error(`[gravitas] unsupported OpenCode V1 ${hookName} payload: args missing from input.args/output.args`);
  }
  if (present.length === 2 && !isDeepStrictEqual(inputArgs, outputArgs)) {
    throw new Error(`[gravitas] ambiguous OpenCode V1 ${hookName} payload: conflicting args fields`);
  }
  return hookName === "before" ? outputArgs ?? inputArgs : inputArgs ?? outputArgs;
}

function hookCallID(input, hookName) {
  const callID = input?.callID;
  if (typeof callID !== "string" || !callID.trim()) {
    throw new Error(`[gravitas] unsupported OpenCode V1 ${hookName} payload: callID missing`);
  }
  return callID;
}

export function parsePatchTargets(args) {
  const patchText = typeof args === "string" ? args : args?.patchText;
  if (typeof patchText !== "string") {
    throw new Error("apply_patch requires a string patchText");
  }
  const lines = patchText.replace(/\r\n?/g, "\n").trim().split("\n");
  if (lines.length < 3 || lines[0] !== "*** Begin Patch" || lines.at(-1) !== "*** End Patch") {
    throw new Error("apply_patch requires Begin Patch and End Patch markers");
  }
  const targets = [];
  for (let index = 1; index < lines.length - 1; index += 1) {
    const line = lines[index];
    const hunk = /^\*\*\* (Add|Update|Delete) File: (.+)$/.exec(line);
    if (hunk) {
      if (!hunk[2].trim() || hunk[2].includes("\0")) {
        throw new Error("apply_patch contains an invalid file path");
      }
      targets.push(hunk[2]);
      if (hunk[1] === "Update" && lines[index + 1]?.startsWith("*** Move to:")) {
        const destination = /^\*\*\* Move to: (.+)$/.exec(lines[index + 1]);
        if (!destination || !destination[1].trim() || destination[1].includes("\0")) {
          throw new Error("apply_patch contains an invalid move destination");
        }
        targets.push(destination[1]);
        index += 1;
      }
      continue;
    }
    if (line.startsWith("*** Move to:")) {
      throw new Error("apply_patch move destination must immediately follow an update file header");
    }
    if (line.startsWith("*** ") && line !== "*** End of File") {
      throw new Error(`apply_patch contains an unsupported file header: ${line}`);
    }
  }
  if (targets.length === 0) throw new Error("apply_patch contains no file targets");
  return targets;
}

function hasMutatingArgs(tool, args) {
  if (!MUTATING_TOOLS.has(tool)) return true;
  if (!args || typeof args !== "object") return false;
  if (tool === "bash") return Boolean(args.command);
  if (tool === "apply_patch") return typeof args.patchText === "string" && Boolean(args.patchText.trim());
  return Boolean(args.filePath || args.path);
}

export function toEnvelope(tool, args, directory, sessionID = "") {
  if (tool === "shell") tool = "bash";
  if (tool === "patch") tool = "apply_patch";
  const envelope = {
    tool: String(tool || ""),
    args: args && typeof args === "object" ? args : {},
    conversation_id: typeof sessionID === "string" ? sessionID : "",
    workspace_roots: directory ? [directory] : [],
    host: "opencode",
    event: "before_action",
  };
  const a = envelope.args;
  switch (envelope.tool) {
    case "read":
      envelope.tool = "view_file";
      envelope.args = { AbsolutePath: a.filePath || a.path || "" };
      break;
    case "edit":
    case "write":
      envelope.tool = "write_to_file";
      envelope.args = { TargetFile: a.filePath || a.path || "" };
      break;
    case "bash":
      envelope.tool = "run_command";
      envelope.args = { CommandLine: a.command || "" };
      break;
    case "grep":
      envelope.tool = "grep_search";
      break;
    case "glob":
      envelope.tool = "find_by_name";
      break;
    case "list":
      envelope.tool = "list_dir";
      break;
    default:
      break;
  }
  return envelope;
}

function decide(directory, tool, args, sessionID = "") {
  const envelope = toEnvelope(tool, args, directory, sessionID);
  let raw;
  try {
    raw = execFileSync("gravitas", ["guard", "--envelope", JSON.stringify(envelope)], {
      encoding: "utf8",
      timeout: 10000,
      cwd: directory,
    });
  } catch (error) {
    const reason = `gravitas guard unreachable (fail-closed): ${error.message}. Run gravitas doctor.`;
    console.error(`[gravitas] deny ${tool}: ${reason}`);
    return { decision: "deny", reason };
  }
  let verdict;
  try {
    verdict = JSON.parse(raw);
  } catch (error) {
    const reason = `gravitas guard output unparseable (fail-closed): ${error.message}`;
    console.error(`[gravitas] deny ${tool}: ${reason}`);
    return { decision: "deny", reason };
  }
  if (!verdict || (verdict.decision !== "allow" && verdict.decision !== "deny")) {
    const reason = `gravitas guard returned unknown verdict (fail-closed): ${raw.slice(0, 200)}`;
    console.error(`[gravitas] deny ${tool}: ${reason}`);
    return { decision: "deny", reason };
  }
  return verdict;
}

function recordOpencodeRead(directory, sessionID, callID, file) {
  if (!directory || !file) return;
  if (typeof sessionID !== "string" || !sessionID) {
    console.error("[gravitas] cannot record read without a session id (fail-closed: no read evidence stored)");
    return;
  }
  try {
    const fileSha256 = createHash("sha256").update(readFileSync(resolve(directory, file))).digest("hex");
    mkdirSync(join(directory, ".gravitas"), { recursive: true });
    appendFileSync(
      join(directory, ".gravitas", "opencode-reads.jsonl"),
      JSON.stringify({ session: sessionID, call_id: callID, file: String(file), source: "read", file_sha256: fileSha256 }) + "\n"
    );
  } catch {
    // Telemetry must never block the tool call; the guard stays fail-closed
    // on its own path and simply sees no recorded read.
  }
}

function readTargetFor(tool, normalizedEnvelope) {
  if (tool !== "read") return "";
  return normalizedEnvelope?.args?.AbsolutePath || "";
}

function validReadResult(output) {
  return Boolean(
    output && typeof output === "object" && !Array.isArray(output) && !output.error &&
    typeof output.title === "string" && typeof output.output === "string" &&
    output.metadata && typeof output.metadata === "object" && !Array.isArray(output.metadata)
  );
}

function completionArgs(tool, args) {
  if (tool === "bash") {
    const command = typeof args?.command === "string" ? args.command : "";
    return {
      command: command.replace(
        /((?:api[_-]?key|token|password|secret|authorization)\s*[:=]\s*)(["']?)[^\s"'&;]+/gi,
        "$1[REDACTED]"
      ),
    };
  }
  const filePath = args?.filePath || args?.path;
  return typeof filePath === "string" ? { filePath } : {};
}

function recordMutationIntent(directory, sessionID, callID, tool, args, paths = []) {
  if (typeof directory !== "string" || !directory) {
    throw new Error(`[gravitas] denied ${tool}: workspace directory unavailable for mutation intent`);
  }
  const event = {
    phase: "intent",
    session_id: sessionID,
    call_id: callID,
    tool,
    args: tool === "bash" ? completionArgs(tool, args) : tool === "apply_patch"
      ? { paths }
      : completionArgs(tool, args),
    success: null,
    timestamp: new Date().toISOString(),
  };
  const path = join(directory, ".gravitas", "opencode-completions.jsonl");
  let fd;
  try {
    const parent = dirname(path);
    mkdirSync(parent, { recursive: true, mode: 0o700 });
    const parentStat = lstatSync(parent);
    if (parentStat.isSymbolicLink() || !parentStat.isDirectory()) {
      throw new Error("mutation ledger directory must be a real directory");
    }
    if (process.platform !== "win32") chmodSync(parent, 0o700);
    try {
      if (lstatSync(path).isSymbolicLink()) throw new Error("mutation ledger must not be a symbolic link");
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
    }
    const flags = constants.O_CREAT | constants.O_APPEND | constants.O_WRONLY |
      (constants.O_NOFOLLOW || 0) | (constants.O_NONBLOCK || 0);
    fd = openSync(path, flags, 0o600);
    const ledgerStat = fstatSync(fd);
    if (!ledgerStat.isFile() || ledgerStat.nlink !== 1) {
      throw new Error("mutation ledger must be a single-link regular file");
    }
    fchmodSync(fd, 0o600);
    const record = Buffer.from(`${JSON.stringify(event)}\n`);
    let written = 0;
    while (written < record.length) {
      const count = writeSync(fd, record, written, record.length - written);
      if (count === 0) throw new Error("mutation ledger write made no progress");
      written += count;
    }
    fsyncSync(fd);
  } catch (error) {
    throw new Error(`[gravitas] denied ${tool}: mutation intent could not be persisted: ${error.message}`);
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

function checkVerdict(tool, verdict) {
  if (verdict?.decision === "deny") {
    throw new Error(`Gravitas denied ${tool}: ${verdict.reason || "policy decision"}`);
  }
  if (verdict?.stale_validator_criteria?.length) {
    console.warn(`[gravitas] prior validator evidence is stale for: ${verdict.stale_validator_criteria.join(", ")}`);
  }
  if (typeof verdict?.warning === "string" && verdict.warning) {
    console.warn(`[gravitas] ${tool}: ${verdict.warning}`);
  }
}

export function createV1Hooks(directory) {
  const pendingReads = new Map();
  return {
    "tool.execute.before": async (input, output) => {
      const tool = input?.tool;
      if (typeof tool !== "string" || !SUPPORTED_TOOLS.has(tool)) {
        throw new Error(`Gravitas denied unsupported OpenCode tool: ${String(tool || "<missing>")}`);
      }
      const sessionID = hookSessionID(input, "before");
      const callID = hookCallID(input, "before");
      const args = hookArgs(input, output, "before");
      if (MUTATING_TOOLS.has(tool) && (typeof sessionID !== "string" || !sessionID.trim())) {
        throw new Error(`Gravitas denied ${tool}: mutating tool requires a session id`);
      }
      if (!hasMutatingArgs(tool, args)) {
        throw new Error(
          `Gravitas denied ${tool}: mutating tool called with missing arguments (fail-closed)`
        );
      }
      let paths = [];
      if (tool === "apply_patch") {
        try {
          paths = parsePatchTargets(args);
        } catch (error) {
          throw new Error(`Gravitas denied apply_patch: ${error.message}`);
        }
        for (const filePath of paths) {
          checkVerdict(tool, decide(directory, "write", { filePath }, sessionID));
        }
      } else {
        checkVerdict(tool, decide(directory, tool, args, sessionID));
      }
      if (MUTATING_TOOLS.has(tool)) {
        recordMutationIntent(directory, sessionID, callID, tool, args, paths);
      } else if (tool === "read" && sessionID) {
        const key = JSON.stringify([sessionID, callID, tool]);
        pendingReads.delete(key);
        pendingReads.set(key, { args, target: readTargetFor(tool, toEnvelope(tool, args, directory, sessionID)) });
        if (pendingReads.size > MAX_PENDING_READS) pendingReads.delete(pendingReads.keys().next().value);
      }
    },
    "tool.execute.after": async (input, output) => {
      const tool = input?.tool;
      try {
        if (tool !== "read" || !READ_EVIDENCE_TOOLS.has(tool)) return;
        const sessionID = hookSessionID(input, "after");
        const callID = hookCallID(input, "after");
        const args = hookArgs(input, output, "after");
        const key = JSON.stringify([sessionID, callID, tool]);
        const pending = pendingReads.get(key);
        pendingReads.delete(key);
        if (!pending || !isDeepStrictEqual(args, pending.args) || !validReadResult(output)) return;
        recordOpencodeRead(directory, sessionID, callID, pending.target);
      } catch (error) {
        console.error(`[gravitas] read evidence not recorded: ${error.message}`);
      }
    },
  };
}

function v2ToolName(tool) {
  if (tool === "shell") return "bash";
  if (tool === "patch") return "apply_patch";
  return tool;
}

function v2SessionID(event, hookName) {
  if (typeof event?.sessionID !== "string" || !event.sessionID.trim()) {
    throw new Error(`[gravitas] unsupported OpenCode V2 ${hookName} payload: sessionID missing`);
  }
  return event.sessionID;
}

function v2CallID(event, hookName) {
  if (typeof event?.id !== "string" || !event.id.trim()) {
    throw new Error(`[gravitas] unsupported OpenCode V2 ${hookName} payload: id missing`);
  }
  return event.id;
}

function v2Args(event, hookName) {
  const args = event?.input;
  if (!args || typeof args !== "object" || Array.isArray(args)) {
    throw new Error(`[gravitas] unsupported OpenCode V2 ${hookName} payload: input must be an object`);
  }
  return args;
}

function validV2ReadResult(event) {
  if (event?.status !== "completed") return false;
  const result = event.result;
  if (!result || typeof result !== "object" || Array.isArray(result)) return false;
  if (typeof result.output === "string" || typeof result.content === "string") return true;
  return Array.isArray(result.content) && result.content.some((item) =>
    item && typeof item === "object" && item.type === "text" && typeof item.text === "string"
  );
}

export function createV2Hooks(directory) {
  const pendingReads = new Map();
  return {
    before: async (event) => {
      const hostTool = event?.tool;
      const tool = v2ToolName(hostTool);
      if (typeof tool !== "string" || !SUPPORTED_TOOLS.has(tool)) {
        throw new Error(`Gravitas denied unsupported OpenCode V2 tool: ${String(hostTool || "<missing>")}`);
      }
      const sessionID = v2SessionID(event, "before");
      const callID = v2CallID(event, "before");
      const args = v2Args(event, "before");
      if (MUTATING_TOOLS.has(tool) && !sessionID.trim()) {
        throw new Error(`Gravitas denied ${hostTool}: mutating tool requires a session id`);
      }
      if (!hasMutatingArgs(tool, args)) {
        throw new Error(`Gravitas denied ${hostTool}: mutating tool called with missing arguments (fail-closed)`);
      }
      let paths = [];
      if (tool === "apply_patch") {
        try {
          paths = parsePatchTargets(args);
        } catch (error) {
          throw new Error(`Gravitas denied ${hostTool}: ${error.message}`);
        }
        for (const filePath of paths) {
          checkVerdict(hostTool, decide(directory, "write", { filePath }, sessionID));
        }
      } else {
        checkVerdict(hostTool, decide(directory, tool, args, sessionID));
      }
      if (MUTATING_TOOLS.has(tool)) {
        recordMutationIntent(directory, sessionID, callID, tool, args, paths);
      } else if (tool === "read") {
        const key = JSON.stringify([sessionID, callID, hostTool]);
        pendingReads.delete(key);
        pendingReads.set(key, { args, target: readTargetFor(tool, toEnvelope(tool, args, directory, sessionID)) });
        if (pendingReads.size > MAX_PENDING_READS) pendingReads.delete(pendingReads.keys().next().value);
      }
    },
    after: async (event) => {
      try {
        if (event?.tool !== "read") return;
        const sessionID = v2SessionID(event, "after");
        const callID = v2CallID(event, "after");
        const args = v2Args(event, "after");
        const key = JSON.stringify([sessionID, callID, event.tool]);
        const pending = pendingReads.get(key);
        pendingReads.delete(key);
        if (!pending || !isDeepStrictEqual(args, pending.args) || !validV2ReadResult(event)) return;
        recordOpencodeRead(directory, sessionID, callID, pending.target);
      } catch (error) {
        console.error(`[gravitas] read evidence not recorded: ${error.message}`);
      }
    },
  };
}
