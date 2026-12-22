// Codela: this repo's production lessons for OpenCode, while it works.
//
// OpenCode loads this file by itself (.opencode/plugin/). It decides nothing: it hands what OpenCode is about to do to
// .codela/before_edit.py, the same script Claude Code, Codex and Gemini CLI run, and passes the answer on:
// - a file is read, or named in a shell command: its lessons are added to what the tool returns;
// - an edit does what a lesson warns about and the file wasn't read first: that edit is refused once, with the lesson;
// - a request names a file or function with lessons: they come with the request;
// - the agent finishes after changing code: it's asked once to check its change. Never when the person stopped it, a
//   model call failed (a used-up quota) or it's a helper agent.
// Needs python3; without it, or on any problem, nothing happens. It never changes your code.
// Managed by Codela (usecodela.com): edits here are replaced on the next update. Delete this file and Codela won't add
// it again.
import { spawn } from "node:child_process"
import { existsSync } from "node:fs"
import { dirname } from "node:path"
import { fileURLToPath } from "node:url"

const SCRIPT = fileURLToPath(new URL("../../.codela/before_edit.py", import.meta.url))
const TIMEOUT_MS = 50000 // the check before finishing waits for Codela's answer; every other call takes a moment

// OpenCode's tools in Claude Code's words, which the script knows. Anything else isn't looked at.
const TOOLS = {
  read: (a) => ["Read", { file_path: a.filePath }],
  write: (a) => ["Write", { file_path: a.filePath, content: a.content }],
  edit: (a) => ["Edit", { file_path: a.filePath, old_string: a.oldString, new_string: a.newString }],
  multiedit: (a) => ["MultiEdit", { file_path: a.filePath,
    edits: (a.edits || []).map((e) => ({ old_string: e.oldString, new_string: e.newString })) }],
  bash: (a) => ["Bash", { command: a.command }, a.workdir],
  apply_patch: (a) => ["apply_patch", { command: a.patchText }],
  patch: (a) => ["apply_patch", { command: a.patchText }],
}

function ask(input) {
  return new Promise((done) => {
    try {
      const { CLAUDE_PROJECT_DIR, GEMINI_PROJECT_DIR, ...env } = process.env
      const child = spawn("python3", [SCRIPT], { cwd: dirname(dirname(SCRIPT)), env: { ...env, CODELA_AGENT: "OpenCode" },
        stdio: ["pipe", "pipe", "ignore"] })
      const timer = setTimeout(() => child.kill(), TIMEOUT_MS)
      let out = ""
      child.stdout.on("data", (d) => (out += d))
      child.on("error", () => { clearTimeout(timer); done(null) })
      child.on("close", () => {
        clearTimeout(timer)
        try { done(JSON.parse(out)) } catch { done(null) }
      })
      child.stdin.on("error", () => {})
      child.stdin.end(JSON.stringify(input))
    } catch { done(null) }
  })
}

export const Codela = async ({ client, directory }) => {
  if (!existsSync(SCRIPT)) return {}
  const waiting = new Map() // tool call -> what it brought up, added to its result
  const checked = new Set() // sessions answering the check's question: the next finish is final

  const tell = (message) => message && client.tui.showToast({ body: { message, variant: "info", duration: 8000 } }).catch(() => {})
  const helper = async (id) => {
    try { return Boolean((await client.session.get({ path: { id } })).data?.parentID) } catch { return true }
  }
  // Finished by itself: the last thing in the session is the agent's answer, whole. Stopped by the person or failed
  // (a quota, the network), it carries an error, and asking then would start again what they just stopped.
  const finished = async (id) => {
    try {
      const last = (await client.session.messages({ path: { id } })).data?.at(-1)?.info
      return last?.role === "assistant" && !last.error && Boolean(last.time?.completed)
    } catch { return false }
  }

  return {
    "chat.message": async ({ sessionID }, { message, parts }) => {
      try {
        const texts = (parts || []).filter((p) => p.type === "text" && !p.synthetic)
        if (!texts.length || (await helper(sessionID))) return
        const r = await ask({ session_id: sessionID, hook_event_name: "UserPromptSubmit", cwd: directory,
          prompt: texts.map((p) => p.text).join("\n") })
        const text = r?.hookSpecificOutput?.additionalContext
        if (text) parts.push({ id: parts.at(-1).id + "c", sessionID, messageID: message.id, type: "text", synthetic: true, text })
        tell(r?.systemMessage)
      } catch {}
    },
    "tool.execute.before": async ({ tool, sessionID, callID }, { args }) => {
      const as = Object.hasOwn(TOOLS, tool) && args ? TOOLS[tool](args) : null
      if (!as) return
      const r = await ask({ session_id: sessionID, hook_event_name: "PreToolUse", cwd: as[2] || directory, tool_name: as[0], tool_input: as[1] })
      const said = r?.hookSpecificOutput || {}
      tell(r?.systemMessage)
      if (said.permissionDecision === "deny") throw new Error(said.permissionDecisionReason) // the agent gets it and tries again
      if (said.additionalContext) waiting.set(callID, said.additionalContext)
    },
    "tool.execute.after": async ({ callID }, output) => {
      const text = waiting.get(callID)
      if (!text) return
      waiting.delete(callID)
      if (output && typeof output.output === "string") output.output += "\n\n" + text
    },
    event: async ({ event }) => {
      if (event.type !== "session.idle") return
      const id = event.properties.sessionID
      const again = checked.delete(id)
      if (!(await finished(id)) || (await helper(id))) return
      const r = await ask({ session_id: id, hook_event_name: "Stop", cwd: directory, stop_hook_active: again })
      tell(r?.systemMessage)
      if (r?.decision !== "block" || !r.reason || !(await finished(id))) return // the person wrote something meanwhile
      checked.add(id)
      await client.session.promptAsync({ path: { id }, body: { parts: [{ type: "text", text: r.reason }] } }).catch(() => checked.delete(id))
    },
  }
}
