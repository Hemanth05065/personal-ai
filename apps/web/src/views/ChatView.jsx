import React, { useCallback, useEffect, useRef, useState } from "react";
import { request } from "../api.js";
import Markdown from "../components/Markdown.jsx";
import ToolCard from "../components/ToolCard.jsx";
import PreviewPane from "../components/PreviewPane.jsx";
import { bestRunnable, exampleInput, fixRequest, isPython } from "../preview.js";
import { splitSources } from "../sources.js";

const WHO = { user: "You", assistant: "Assistant", error: "Problem" };
const MAX_FIXES = 3;

function parseTool(content) {
  try { return JSON.parse(content); } catch { return null; }
}

function Thinking() {
  return <div className="skeleton" role="status" aria-label="The assistant is thinking"><span /><span /></div>;
}

/** What the server is doing right now: "Searching the web for …", "Reading python.org…". */
function Progress({ text }) {
  return <p className="progress" role="status"><span className="progress-dot" aria-hidden="true" />{text}</p>;
}

/** Today at a glance, on the empty chat: overdue and due to-dos, and the rest of today's reminders. */
function Today({ show }) {
  const [day, setDay] = useState(null);
  useEffect(() => {
    if (!show) return undefined;
    let live = true;
    request("/briefing").then((data) => { if (live) setDay(data); }).catch(() => { if (live) setDay(null); });
    return () => { live = false; };
  }, [show]);
  if (!show || !day) return null;
  const date = new Date(`${day.date}T12:00:00`).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
  const time = (value) => new Date(value).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  const empty = !day.overdue.length && !day.today.length && !day.reminders_today.length && !day.gone_off.length;
  return <section className="today" aria-label="Today">
    <p className="today-date">{date}</p>
    {empty ? <p className="muted">Nothing due today{day.open_todos ? `; ${day.open_todos} open to-do${day.open_todos === 1 ? "" : "s"} on your list` : ""}.</p>
      : <ul className="today-list">
        {day.gone_off.map((item) => <li key={item.id} className="is-overdue">Reminder: {item.text}</li>)}
        {day.overdue.map((item) => <li key={item.id} className="is-overdue">Overdue: {item.title}</li>)}
        {day.today.map((item) => <li key={item.id}>{item.title}</li>)}
        {day.reminders_today.map((item) => <li key={item.id}><span className="muted">{time(item.due_at)}</span> {item.text}</li>)}
      </ul>}
    <p className="today-links"><a href="#/todos">To-dos</a> · <a href="#/reminders">Reminders</a></p>
  </section>;
}

function Sources({ sources }) {
  return <nav className="source-chips" aria-label="Sources">
    <span className="muted">Sources</span>
    {sources.map((source) => <a key={source.url} className="source-chip" href={source.url} target="_blank"
      rel="noreferrer noopener" title={source.title}>{source.host}</a>)}
  </nav>;
}

export default function ChatView({ chat, notify, modelReady, refreshSafety }) {
  const { messages, busy, send } = chat;
  // Do-it mode: the user's own commands run without an approval click (saved per user on the server).
  const [doIt, setDoIt] = useState(null);
  useEffect(() => { request("/settings/me").then((s) => setDoIt(s.autopilot)).catch(() => setDoIt(false)); }, []);
  // Web search: everyday questions are searched on DuckDuckGo first (saved per user).
  const [web, setWeb] = useState(null); // { on, available }
  useEffect(() => { request("/settings/me").then((s) => setWeb({ on: s.web_search, available: s.web_available })).catch(() => setWeb(null)); }, []);
  async function toggleWeb() {
    try {
      const saved = await request("/settings/me", { method: "PUT", body: JSON.stringify({ web_search: !web.on }) });
      setWeb({ on: saved.web_search, available: saved.web_available });
      notify(saved.web_search
        ? "Web search is on. Everyday questions are searched on DuckDuckGo before the answer; only your question is sent."
        : "Web search is off. Questions stay on this computer unless the model asks to look something up.");
    } catch (error) { notify(error.message, "error"); }
  }
  async function toggleDoIt() {
    try {
      const saved = await request("/settings/me", { method: "PUT", body: JSON.stringify({ autopilot: !doIt }) });
      setDoIt(saved.autopilot);
      notify(saved.autopilot ? "Do-it mode is on. File changes you ask for run straight away, and each one can be undone." : "Do-it mode is off. File changes wait for your approval.");
    } catch (error) { notify(error.message, "error"); }
  }
  // Code preview beside the chat: { lang, code, title, test }.
  const [preview, setPreview] = useState(null);
  const [testStatus, setTestStatus] = useState(null); // preparing | testing | passed | untested | fixing | failed
  const openPreview = (lang, code, title = "Code from the chat") => { setTestStatus(null); setPreview({ lang, code, title }); };
  // Self-check loop: a coding reply is run and played automatically; errors go back to the
  // coder as a visible message, at most MAX_FIXES times per request you send.
  const fixAttempts = useRef(0);
  const autoOpened = useRef(null);
  const latestJob = useRef(null);
  useEffect(() => {
    // Only live replies carry `coding`, so reopening an old conversation doesn't start a test.
    const last = messages[messages.length - 1];
    if (!last || last.role !== "assistant" || last.streaming || !last.coding || autoOpened.current === last) return;
    autoOpened.current = last;
    const block = bestRunnable(last.content);
    if (!block) return;
    const title = fixAttempts.current ? `Fixed version (attempt ${fixAttempts.current})` : "Latest coding reply";
    const given = exampleInput(last.content);
    // Only the newest reply's test may open the panel (no effect cleanup: StrictMode's
    // second run would cancel the first and, seeing autoOpened, never start another).
    const job = {};
    latestJob.current = job;
    (async () => {
      let input = given;
      // A Python program that reads input can only be tested with input in its own format.
      // The coders rarely write an example, so ask the fast coder for one.
      if (!input && isPython(block.lang) && /\binput\s*\(/.test(block.code)) {
        setTestStatus("preparing");
        notify("Writing a sample input so the program can be tested…");
        try {
          input = (await request("/chat/example-input", { method: "POST", body: JSON.stringify({ code: block.code, big: last.big === true }) })).input;
        } catch { /* test without input; it reports "needs input" */ }
        notify(null);
      }
      if (latestJob.current !== job) return;
      setTestStatus("testing");
      setPreview({ ...block, test: true, input, title });
    })();
  }, [messages, notify]);
  // A new (empty) chat starts without the previous chat's Output panel.
  useEffect(() => {
    if (!messages.length) { setPreview(null); setTestStatus(null); }
  }, [messages.length]);
  const onTestDone = useCallback((errors, code, lang, untested = false) => {
    if (!errors.length) { setTestStatus(untested ? "untested" : "passed"); return; }
    if (fixAttempts.current >= MAX_FIXES) { setTestStatus("failed"); return; }
    fixAttempts.current += 1;
    setTestStatus("fixing");
    send(fixRequest(errors, fixAttempts.current, MAX_FIXES, code, lang));
  }, [send]);
  const [input, setInput] = useState("");
  const [listening, setListening] = useState(false);
  const endRef = useRef(null);

  // The assistant's reply bubble already exists once streaming starts.
  const waitingOnReply = messages[messages.length - 1]?.streaming === true;

  useEffect(() => {
    // Smooth scrolling on every streamed fragment would lag behind the text.
    const calm = busy || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    endRef.current?.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "end" });
  }, [messages, busy]);

  // Current approval status for every proposal on screen, so reopened chats aren't stale.
  const approvalIds = messages.flatMap((message) => (message.role === "tool_event"
    ? [parseTool(message.content)?.approval_id]
    : (message.tools || []).map((tool) => tool.approval_id))).filter(Boolean);
  const approvalKey = approvalIds.join(",");
  const [approvalStatus, setApprovalStatus] = useState({});
  useEffect(() => {
    if (!approvalKey || busy) return;
    let live = true;
    request("/approvals")
      .then((items) => { if (live) setApprovalStatus(Object.fromEntries(items.map((item) => [item.id, item.status]))); })
      .catch(() => { /* cards fall back to the status saved with them */ });
    return () => { live = false; };
  }, [approvalKey, busy]);

  const card = (tool) => <ToolCard key={tool.id} tool={tool} approvalStatus={approvalStatus[tool.approval_id]}
    notify={notify} onDecided={refreshSafety} onRun={openPreview} />;

  async function submit(event) {
    event.preventDefault();
    const text = input.trim();
    if (!text || busy) return;
    setInput("");
    fixAttempts.current = 0; // a new request gets its own fix attempts
    await send(text);
    refreshSafety(); // a proposal changes the approvals count in the top bar
  }

  // Dictation is recorded here and transcribed by the local server (faster-whisper).
  // The browser's own speech recognition is never used: Chrome sends that audio to Google.
  const recorder = useRef(null);
  const [transcribing, setTranscribing] = useState(false);
  async function dictate() {
    if (recorder.current) { recorder.current.stop(); return; }
    let stream;
    try {
      const status = await request("/voice/status");
      if (!status.local_dictation) {
        notify("Local dictation isn’t set up on this computer yet (see the readme). Your voice is never sent online.", "error");
        return;
      }
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      notify(error.name === "NotAllowedError" ? "Microphone access was blocked." : error.message, "error");
      return;
    }
    const chunks = [];
    const media = new MediaRecorder(stream);
    recorder.current = media;
    media.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
    media.onstop = async () => {
      stream.getTracks().forEach((track) => track.stop());
      recorder.current = null;
      setListening(false);
      if (!chunks.length) return;
      const audio = new Blob(chunks, { type: media.mimeType || "audio/webm" });
      setTranscribing(true);
      try {
        const language = encodeURIComponent(navigator.language || "");
        const { text } = await request(`/voice/transcribe?language=${language}`,
          { method: "POST", body: audio, headers: { "Content-Type": audio.type } });
        if (text) setInput((current) => `${current}${current ? " " : ""}${text}`);
        else notify("No speech was heard. Try again a little closer to the microphone.");
      } catch (error) { notify(`Dictation failed: ${error.message}`, "error"); }
      finally { setTranscribing(false); }
    };
    media.start();
    setListening(true);
  }
  useEffect(() => () => recorder.current?.stop(), []);

  function speak(text) {
    if (!("speechSynthesis" in window)) { notify("Reading aloud isn’t supported by this browser.", "error"); return; }
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(new SpeechSynthesisUtterance(text));
  }

  return <div className={`chat-wrap${preview ? " has-preview" : ""}`}>
  <div className="chat">
    {/* aria-busy while streaming: screen readers announce the finished reply once, not every fragment. */}
    <div className="messages" role="log" aria-live="polite" aria-busy={busy} aria-label="Conversation">
      <div className="messages-inner">
        {!messages.length && !busy && <div className="intro">
          <h2>What would you like to work on?</h2>
          <p className="muted">Replies come from this computer. {web?.on
            ? "Web search is on: everyday questions are sent to DuckDuckGo first, and those answers are labelled."
            : "Web searches send only the search words or link."}</p>
          <Today show={!messages.length && !busy} />
          {modelReady === false && <p className="field-error" role="alert">Ollama isn’t running, so replies will fail. Start Ollama, then send your message.</p>}
        </div>}
        {messages.map((message, index) => {
          const key = message.id || index;
          if (message.role === "tool_event") {
            // A saved proposal from an earlier turn.
            const tool = parseTool(message.content);
            return tool && <article className="msg msg-assistant" key={key}>
              <p className="msg-who">Assistant action</p>
              {card(tool)}
            </article>;
          }
          const tools = message.tools || [];
          const { body, sources } = message.role === "assistant" ? splitSources(message.content || "") : { body: message.content, sources: [] };
          return <article className={`msg msg-${message.role}`} key={key}>
            <p className="msg-who">{WHO[message.role] || message.role}{message.coding && <span className="msg-tag">{message.big ? "Big coding model (slower, more careful)" : "Coding model"}</span>}{message.searched && <span className="msg-tag">Searched the web</span>}</p>
            {tools.map(card)}
            {message.role === "assistant"
              ? (message.streaming && !message.content
                ? (message.status || tools.length ? null : <Thinking />)
                : body && <Markdown text={body} onRun={message.streaming ? undefined : openPreview} />)
              : <p className="msg-text">{message.content}</p>}
            {message.streaming && message.status && <Progress text={message.status} />}
            {sources.length > 0 && <Sources sources={sources} />}
            {message.stopped && <p className="muted">Stopped. The text above was kept.</p>}
            {message.role === "assistant" && !message.streaming && body && <button type="button" className="btn btn-quiet btn-sm" onClick={() => speak(body)}>Read aloud</button>}
          </article>;
        })}
        {busy && !waitingOnReply && <article className="msg msg-assistant">
          <p className="msg-who">Assistant</p>
          <Thinking />
        </article>}
        <div ref={endRef} />
      </div>
    </div>
    <form className="composer" onSubmit={submit}>
      <textarea aria-label="Message" rows={2} value={input} placeholder="Message your assistant" onChange={(event) => setInput(event.target.value)}
        onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) submit(event); }} />
      <div className="composer-actions">
        {web?.available && <button type="button" className={`btn btn-sm do-it${web.on ? " is-on" : ""}`} aria-pressed={web.on} onClick={toggleWeb}
          title="When on, everyday questions are sent to DuckDuckGo before the assistant answers">Web search: {web.on ? "On" : "Off"}</button>}
        {doIt !== null && <button type="button" className={`btn btn-sm do-it${doIt ? " is-on" : ""}`} aria-pressed={doIt} onClick={toggleDoIt}>Do-it mode: {doIt ? "On" : "Off"}</button>}
        <button type="button" className="btn" onClick={dictate} aria-pressed={listening} disabled={transcribing}
          title="Recorded and turned into text on this computer">{transcribing ? "Transcribing…" : listening ? "Stop dictating" : "Dictate"}</button>
        {busy
          ? <button type="button" className="btn btn-primary" onClick={chat.stop}>Stop</button>
          : <button type="submit" className="btn btn-primary" disabled={!input.trim()}>Send</button>}
      </div>
      <p className="muted composer-hint">{doIt
        ? "Do-it mode: file changes you ask for run straight away; use Undo on a card to reverse one. If a task reads your files first, it still asks."
        : "Enter sends, Shift+Enter adds a line. File changes wait for your approval."}</p>
    </form>
  </div>
  {preview && <PreviewPane preview={preview} testStatus={testStatus} onTestDone={onTestDone}
    onClose={() => { setPreview(null); setTestStatus(null); }} />}
  </div>;
}
