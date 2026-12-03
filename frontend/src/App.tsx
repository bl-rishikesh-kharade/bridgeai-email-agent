import { useEffect, useRef, useState } from "react";
import {
  LoaderCircle,
  Mail,
  PanelLeft,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  SquarePen,
} from "lucide-react";
import Markdown from "react-markdown";

import type {
  AuthStatus,
  ChatEmailOption,
  ChatResponse,
  ChatThread,
  Message,
  QuickPromptItem,
  ThemeMode,
} from "./types";
import { Sidebar } from "./components/Sidebar";
import { SettingsMenu } from "./components/SettingsMenu";
import { EmailCard } from "./components/EmailCard";
import { EmailActionToolbar } from "./components/EmailActionToolbar";
import { ChatComposer } from "./components/ChatComposer";

const THEME_STORAGE_KEY = "bridgeai_theme";
const ACTIVE_THREAD_SESSION_KEY = "bridgeai_active_thread_id";
const MAX_STORED_THREADS = 30;

function threadsStorageKey(email?: string | null): string {
  const safeEmail = (email || "default").trim().toLowerCase();
  return `bridgeai_chats_v1:${safeEmail}`;
}

function loadThemeMode(): ThemeMode {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === "light" || saved === "dark" || saved === "system") {
      return saved;
    }
  } catch {
    // Ignore storage access errors
  }
  return "light";
}

function getSystemPrefersDark(): boolean {
  if (typeof window === "undefined" || !window.matchMedia) return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function createId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `msg-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function hydrateMessages(rawMessages: unknown): Message[] {
  if (!Array.isArray(rawMessages)) return [];
  return rawMessages.map((m) => ({
    ...(m as Message),
    time: new Date((m as { time: string }).time || Date.now()),
  }));
}

function loadStoredThreads(email?: string | null): ChatThread[] {
  try {
    const raw = localStorage.getItem(threadsStorageKey(email));
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .map((t) => ({
        id: String(t.id || createId()),
        title: String(t.title || "New chat"),
        updatedAt: String(t.updatedAt || new Date().toISOString()),
        messages: hydrateMessages(t.messages),
      }))
      .filter((t) => t.messages.length > 0)
      .slice(0, MAX_STORED_THREADS);
  } catch {
    return [];
  }
}

function saveStoredThreads(email: string | null | undefined, threads: ChatThread[]): void {
  try {
    localStorage.setItem(
      threadsStorageKey(email),
      JSON.stringify(threads.slice(0, MAX_STORED_THREADS))
    );
  } catch {
    // Ignore storage quota errors
  }
}

function deriveThreadTitle(messages: Message[]): string {
  const firstUser = messages.find((m) => m.role === "user");
  const raw = (firstUser?.text || "New chat").replace(/\s+/g, " ").trim();
  return raw.length > 48 ? `${raw.slice(0, 48).trim()}…` : raw || "New chat";
}

const QUICK_PROMPTS: QuickPromptItem[] = [
  {
    label: "Unread important",
    prompt: "Show my unread important emails",
    filterId: "important_unread",
    icon: "important",
  },
  {
    label: "Unread emails",
    prompt: "Show my unread emails",
    icon: "unread",
  },
  {
    label: "Check spam",
    prompt: "Show me emails in spam",
    icon: "spam",
  },
  {
    label: "Sent recently",
    prompt: "What emails did I send recently?",
    icon: "sent",
  },
];

function App() {
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const [checkingAuth, setCheckingAuth] = useState(true);
  const [connecting, setConnecting] = useState(false);
  const [switchingAccount, setSwitchingAccount] = useState(false);
  const [authError, setAuthError] = useState("");

  const [threads, setThreads] = useState<ChatThread[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadingText, setLoadingText] = useState("Thinking…");
  const [error, setError] = useState("");

  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);

  const [selectedEmailIds, setSelectedEmailIds] = useState<Set<string>>(new Set());
  const [markedReadIds, setMarkedReadIds] = useState<Set<string>>(new Set());
  const [markingRead, setMarkingRead] = useState(false);

  const [themeMode, setThemeMode] = useState<ThemeMode>(loadThemeMode);
  const [systemDark, setSystemDark] = useState<boolean>(getSystemPrefersDark);

  const resolvedTheme: "light" | "dark" =
    themeMode === "system" ? (systemDark ? "dark" : "light") : themeMode;

  const chatBodyRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!window.matchMedia) return;
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = (event: MediaQueryListEvent) => setSystemDark(event.matches);
    setSystemDark(media.matches);
    if (typeof media.addEventListener === "function") {
      media.addEventListener("change", onChange);
      return () => media.removeEventListener("change", onChange);
    }
    media.addListener(onChange);
    return () => media.removeListener(onChange);
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, themeMode);
    } catch {
      // Ignore storage access errors
    }
    document.documentElement.setAttribute("data-theme", resolvedTheme);
    document.documentElement.style.colorScheme = resolvedTheme;
    const themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) {
      themeMeta.setAttribute("content", resolvedTheme === "dark" ? "#111827" : "#ffffff");
    }
  }, [themeMode, resolvedTheme]);

  useEffect(() => {
    void checkAuth();
  }, []);

  // Load saved threads for connected Gmail account & restore active thread on Ctrl+R
  useEffect(() => {
    if (!auth?.connected) return;
    const stored = loadStoredThreads(auth.email);
    setThreads(stored);

    try {
      const savedActiveId = sessionStorage.getItem(ACTIVE_THREAD_SESSION_KEY);
      if (savedActiveId) {
        const found = stored.find((t) => t.id === savedActiveId);
        if (found) {
          setActiveThreadId(found.id);
          setMessages(found.messages);
          return;
        }
      }
    } catch {
      // Ignore storage errors
    }
    setActiveThreadId(null);
    setMessages([]);
  }, [auth?.connected, auth?.email]);

  useEffect(() => {
    if (!auth?.connected) return;
    const timer = window.setTimeout(() => {
      void fetch("/api/sync/now", { method: "POST" }).catch(() => {});
    }, 300);
    return () => window.clearTimeout(timer);
  }, [auth?.connected]);

  // Persist active thread ID in sessionStorage for page reload continuity
  useEffect(() => {
    try {
      if (activeThreadId) {
        sessionStorage.setItem(ACTIVE_THREAD_SESSION_KEY, activeThreadId);
      } else {
        sessionStorage.removeItem(ACTIVE_THREAD_SESSION_KEY);
      }
    } catch {
      // Ignore
    }
  }, [activeThreadId]);

  // Smoothly scroll internal chat container when messages update
  useEffect(() => {
    const el = chatBodyRef.current;
    if (!el) return;
    if (messages.length > 0 || busy) {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    }
  }, [messages, busy]);

  function commitMessagesToThreads(nextMessages: Message[], targetThreadId: string | null): string | null {
    if (!auth?.connected || nextMessages.length === 0) return targetThreadId;
    const resolvedId = targetThreadId || createId();
    const nowIso = new Date().toISOString();

    setThreads((prev) => {
      const existing = prev.find((t) => t.id === resolvedId);
      const updatedThread: ChatThread = {
        id: resolvedId,
        title: existing?.title || deriveThreadTitle(nextMessages),
        updatedAt: nowIso,
        messages: nextMessages,
      };
      const rest = prev.filter((t) => t.id !== resolvedId);
      const nextThreads = [updatedThread, ...rest].slice(0, MAX_STORED_THREADS);
      saveStoredThreads(auth.email, nextThreads);
      return nextThreads;
    });

    if (!targetThreadId) {
      setActiveThreadId(resolvedId);
    }
    return resolvedId;
  }

  function handleResetChat() {
    setActiveThreadId(null);
    setMessages([]);
    setDraft("");
    setError("");
    setSelectedEmailIds(new Set());
    setMarkedReadIds(new Set());
  }

  function handleSelectThread(threadId: string) {
    if (busy) return;
    const found = threads.find((t) => t.id === threadId);
    if (!found) return;
    setActiveThreadId(found.id);
    setMessages(found.messages);
    setDraft("");
    setError("");
    setSelectedEmailIds(new Set());
    setMarkedReadIds(new Set());
  }

  function handleDeleteThread(threadId: string) {
    setThreads((prev) => {
      const next = prev.filter((t) => t.id !== threadId);
      saveStoredThreads(auth?.email, next);
      return next;
    });
    if (activeThreadId === threadId) {
      handleResetChat();
    }
  }

  async function checkAuth() {
    setCheckingAuth(true);
    setAuthError("");
    try {
      const response = await fetch("/auth/status", { cache: "no-store" });
      const data = (await response.json().catch(() => ({}))) as AuthStatus;
      if (!response.ok) throw new Error(data.detail || "Could not check the Google connection.");
      setAuth(data);
    } catch (caught) {
      setAuth((current) => (current?.connected ? current : { connected: false }));
      setAuthError(caught instanceof Error ? caught.message : "Could not reach BridgeAI.");
    } finally {
      setCheckingAuth(false);
    }
  }

  async function connectGoogle() {
    setConnecting(true);
    setAuthError("");
    try {
      const response = await fetch("/auth/connect", { method: "POST" });
      const data = (await response.json().catch(() => ({}))) as AuthStatus;
      if (!response.ok) throw new Error(data.detail || "Google authorization could not be completed.");
      if (data.redirect) {
        window.location.href = data.redirect;
        return;
      }
      setAuth(data);
    } catch (caught) {
      setAuthError(caught instanceof Error ? caught.message : "Google authorization could not be completed.");
    } finally {
      setConnecting(false);
    }
  }

  async function switchGoogleAccount() {
    setSwitchingAccount(true);
    setError("");
    try {
      const response = await fetch("/auth/disconnect", { method: "POST" });
      const data = (await response.json().catch(() => ({}))) as AuthStatus;
      if (!response.ok) throw new Error(data.detail || "The Google account could not be disconnected.");
      setActiveThreadId(null);
      setMessages([]);
      setThreads([]);
      setDraft("");
      setAuthError("");
      setSelectedEmailIds(new Set());
      setMarkedReadIds(new Set());
      setAuth(data);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The Google account could not be disconnected.");
    } finally {
      setSwitchingAccount(false);
    }
  }

  function toggleSelectEmail(id: string) {
    setSelectedEmailIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  }

  function toggleSelectAll(options: ChatEmailOption[]) {
    const unreadOptions = options.filter((e) => !markedReadIds.has(e.id));
    const allSelected = unreadOptions.every((e) => selectedEmailIds.has(e.id));
    setSelectedEmailIds((prev) => {
      const next = new Set(prev);
      if (allSelected) {
        unreadOptions.forEach((e) => next.delete(e.id));
      } else {
        unreadOptions.forEach((e) => next.add(e.id));
      }
      return next;
    });
  }

  async function handleMarkSelectedAsRead(idsToMark: string[]) {
    if (idsToMark.length === 0 || markingRead) return;
    setMarkingRead(true);
    try {
      const response = await fetch("/agent/emails/mark-read", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email_ids: idsToMark }),
      });
      const data = await response.json().catch(() => ({}));
      if (response.ok && data.success) {
        setMarkedReadIds((prev) => {
          const next = new Set(prev);
          idsToMark.forEach((id) => next.add(id));
          return next;
        });
        setSelectedEmailIds((prev) => {
          const next = new Set(prev);
          idsToMark.forEach((id) => next.delete(id));
          return next;
        });
      }
    } catch (err) {
      console.error("Failed to mark emails as read", err);
    } finally {
      setMarkingRead(false);
    }
  }

  async function submitMessage(text: string, filterId?: "important_unread") {
    const clean = text.trim();
    if (!clean || busy) return;
    setError("");

    if (filterId === "important_unread") {
      setLoadingText("Fetching unread important emails…");
    } else if (/\b(mail|email|inbox|unread|spam|trash|sent|draft|summar|search|find|sender|from|recent)\b/i.test(clean)) {
      setLoadingText("Checking your Gmail…");
    } else {
      setLoadingText("Thinking…");
    }

    const historyPayload = messages.slice(-6).map((m) => {
      if (m.role === "assistant" && m.emailOptions && m.emailOptions.length > 0) {
        const cardList = m.emailOptions
          .slice(0, 10)
          .map((e, i) => `${i + 1}. "${e.subject}" from ${e.sender} [id:${e.id}]`)
          .join("; ");
        return {
          role: m.role,
          text: `${m.text}\n[Displayed email cards: ${cardList}]`.slice(0, 3900),
        };
      }
      return {
        role: m.role,
        text: m.text.slice(0, 3900),
      };
    });

    const latestWithIds = [...messages]
      .reverse()
      .find((m) => m.role === "assistant" && m.referencedEmailIds && m.referencedEmailIds.length > 0);
    const contextEmailIds = latestWithIds?.referencedEmailIds || [];

    const userMsg: Message = {
      id: createId(),
      role: "user",
      text: clean,
      time: new Date(),
    };
    const withUser = [...messages, userMsg];
    setMessages(withUser);
    const threadIdForTurn = commitMessagesToThreads(withUser, activeThreadId);

    setDraft("");
    setBusy(true);

    const abortController = new AbortController();
    const timeoutId = window.setTimeout(() => abortController.abort(), 45000);

    try {
      const response = await fetch("/agent/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: clean,
          filter_id: filterId,
          context_email_ids: contextEmailIds,
          history: historyPayload,
        }),
        signal: abortController.signal,
      });
      clearTimeout(timeoutId);
      const data = (await response.json().catch(() => ({}))) as Partial<ChatResponse>;
      if (!response.ok) throw new Error(data.detail || `The request failed (${response.status}).`);

      if (data.auth_required) {
        try {
          const refreshRes = await fetch("/auth/status", { cache: "no-store" });
          const refreshData = (await refreshRes.json().catch(() => ({}))) as AuthStatus;
          if (refreshData?.connected) {
            setAuth(refreshData);
            return;
          }
        } catch {
          // Fall through
        }
        setAuth({ connected: false });
        setAuthError("Your Google authorization has expired. Please connect your Google account to continue.");
        return;
      }

      const assistantMsg: Message = {
        id: createId(),
        role: "assistant",
        text: data.response || "I couldn't complete that request.",
        time: new Date(),
        emailOptions: data.email_options,
        suggestedChoices: data.suggested_choices,
        referencedEmailIds: data.referenced_email_ids,
      };
      const nextMsgs = [...withUser, assistantMsg];
      setMessages(nextMsgs);
      commitMessagesToThreads(nextMsgs, threadIdForTurn);
    } catch (caught) {
      clearTimeout(timeoutId);
      const isTimeout = caught instanceof Error && caught.name === "AbortError";
      const message = isTimeout
        ? "The request took longer than expected. Please try again."
        : caught instanceof Error
        ? caught.message
        : "The request could not be completed.";
      setError(message);
      const fallbackMsg: Message = {
        id: createId(),
        role: "assistant",
        text: isTimeout
          ? filterId === "important_unread"
            ? "The request timed out while fetching from Gmail. Please tap **Unread important** to retry."
            : "The request timed out waiting for the AI response. Please try again."
          : message.includes("504")
          ? "The server timed out while processing your request. Please try again."
          : "I couldn't complete that request right now. Please try again.",
        time: new Date(),
      };
      const nextMsgs = [...withUser, fallbackMsg];
      setMessages(nextMsgs);
      commitMessagesToThreads(nextMsgs, threadIdForTurn);
    } finally {
      clearTimeout(timeoutId);
      setBusy(false);
    }
  }

  // Initial auth loading state
  if (checkingAuth) {
    return (
      <div className="auth-screen auth-loading">
        <div className="auth-loading-inner">
          <LoaderCircle size={26} className="spin" />
          <span>Connecting…</span>
        </div>
      </div>
    );
  }

  // Disconnected / Login screen
  if (!auth?.connected) {
    return (
      <div className="auth-screen">
        <header className="auth-topbar">
          <a className="brand" href="/" aria-label="BridgeAI Email Agent home">
            <span className="brand-mark">
              <Mail size={18} />
            </span>
            <span className="brand-text">
              <strong>BridgeAI</strong>
              <span>Email Agent</span>
            </span>
          </a>
          <div className="topbar-right">
            <SettingsMenu
              themeMode={themeMode}
              resolvedTheme={resolvedTheme}
              onChangeTheme={setThemeMode}
              placement="bottom"
            />
          </div>
        </header>
        <main className="auth-main">
          <section className="auth-card">
            <div className="auth-icon">
              <Mail size={22} />
            </div>
            <h1>Connect your Gmail</h1>
            <p>
              Search every folder, summarize important threads, and ask anything about your inbox in seconds.
            </p>
            {authError && (
              <div className="inline-error" role="status">
                {authError}
              </div>
            )}
            <button
              className="primary-button connect-button"
              type="button"
              onClick={() => void connectGoogle()}
              disabled={connecting}
            >
              {connecting ? <LoaderCircle size={16} className="spin" /> : <Mail size={16} />}
              <span>{connecting ? "Connecting…" : "Connect Google"}</span>
            </button>
            <button
              className="auth-refresh"
              type="button"
              onClick={() => void checkAuth()}
              disabled={connecting}
            >
              <RefreshCw size={13} />
              <span>Check connection again</span>
            </button>
            <p className="auth-privacy">
              <ShieldCheck size={14} />
              <span>Encrypted OAuth · Lightweight summary index only · Raw emails stay in Gmail.</span>
            </p>
          </section>
        </main>
      </div>
    );
  }

  const statusLabel = busy ? loadingText : "Idle";

  // Connected Chat Workspace (Two-column ChatGPT-style Sidebar + Clean Canvas)
  return (
    <div className="app-layout">
      <Sidebar
        open={sidebarOpen}
        mobileOpen={mobileSidebarOpen}
        email={auth.email}
        busy={busy}
        switchingAccount={switchingAccount}
        threads={threads}
        activeThreadId={activeThreadId}
        themeMode={themeMode}
        resolvedTheme={resolvedTheme}
        onToggleDesktop={() => setSidebarOpen((prev) => !prev)}
        onCloseMobile={() => setMobileSidebarOpen(false)}
        onNewChat={handleResetChat}
        onSelectThread={handleSelectThread}
        onDeleteThread={handleDeleteThread}
        onChangeTheme={setThemeMode}
        onSwitchAccount={() => void switchGoogleAccount()}
      />

      <div className="main-panel">
        <div className={`canvas-top-controls ${sidebarOpen ? "sidebar-expanded" : ""}`}>
          <button
            type="button"
            className="canvas-icon-btn mobile-menu-btn"
            onClick={() => setMobileSidebarOpen(true)}
            title="Open sidebar"
            aria-label="Open sidebar"
          >
            <PanelLeft size={18} />
          </button>

          {!sidebarOpen && (
            <>
              <button
                type="button"
                className="canvas-icon-btn desktop-reopen-btn"
                onClick={() => setSidebarOpen(true)}
                title="Open sidebar"
                aria-label="Open sidebar"
              >
                <PanelLeft size={18} />
              </button>
              <button
                type="button"
                className="canvas-icon-btn desktop-reopen-btn"
                disabled={busy}
                onClick={handleResetChat}
                title="New chat"
                aria-label="New chat"
              >
                <SquarePen size={17} />
              </button>
            </>
          )}
        </div>

        <main className="workspace-shell">
          <section
            className={`chat-stage ${messages.length === 0 ? "is-empty" : "has-messages"}`}
            aria-label="Email Agent conversation"
          >
            {messages.length === 0 ? (
              <>
                <div className="empty-state">
                  <div className="empty-hero">
                    <h1>What&apos;s on the agenda today?</h1>
                  </div>

                  <div className="empty-bot-banner" role="note">
                    <strong>BridgeAI:</strong> Hello! Tap the <strong>+</strong> button or ask me anything about your emails.
                  </div>

                  <ChatComposer
                    draft={draft}
                    busy={busy}
                    error={error}
                    statusLabel={statusLabel}
                    quickPrompts={QUICK_PROMPTS}
                    centered
                    onDraftChange={setDraft}
                    onSubmitMessage={(text, filterId) => void submitMessage(text, filterId)}
                  />
                </div>

                <div className="empty-footer">
                  <ShieldCheck size={12} />
                  <span>Lightweight summary index only · Raw emails stay in Gmail</span>
                </div>
              </>
            ) : (
              <>
                <div className="chat-body" ref={chatBodyRef}>
                  <div className="message-list">
                    {messages.map((message, idx) => (
                      <article className={`message-row ${message.role}`} key={message.id}>
                        {message.role === "assistant" && (
                          <div className="message-avatar" aria-hidden="true">
                            <Sparkles size={14} />
                          </div>
                        )}
                        <div className="message-content">
                          <div className={`message-bubble ${message.role}`}>
                            {message.role === "assistant" ? (
                              <div className="markdown-content">
                                <Markdown>{message.text}</Markdown>
                              </div>
                            ) : (
                              message.text
                            )}
                          </div>

                          {message.role === "assistant" &&
                            idx === messages.length - 1 &&
                            message.suggestedChoices &&
                            message.suggestedChoices.length > 0 && (
                              <div className="choice-pills" role="group" aria-label="Suggested follow-up choices">
                                {message.suggestedChoices.map((choice) => (
                                  <button
                                    key={`${message.id}-${choice.label}`}
                                    type="button"
                                    className="choice-pill"
                                    disabled={busy}
                                    onClick={() => void submitMessage(choice.prompt)}
                                  >
                                    <span>{choice.label}</span>
                                  </button>
                                ))}
                              </div>
                            )}

                          {message.emailOptions && message.emailOptions.length > 0 && (
                            <div className="email-options-container">
                              <EmailActionToolbar
                                options={message.emailOptions}
                                selectedEmailIds={selectedEmailIds}
                                markedReadIds={markedReadIds}
                                markingRead={markingRead}
                                onToggleSelectAll={() => toggleSelectAll(message.emailOptions!)}
                                onMarkSelectedAsRead={() => {
                                  const idsToMark = message
                                    .emailOptions!.filter(
                                      (e) => selectedEmailIds.has(e.id) && !markedReadIds.has(e.id)
                                    )
                                    .map((e) => e.id);
                                  void handleMarkSelectedAsRead(idsToMark);
                                }}
                              />

                              <div className="email-options">
                                {message.emailOptions.map((email) => (
                                  <EmailCard
                                    key={email.id}
                                    email={email}
                                    isSelected={selectedEmailIds.has(email.id)}
                                    isMarkedRead={markedReadIds.has(email.id)}
                                    onToggleSelect={toggleSelectEmail}
                                  />
                                ))}
                              </div>
                            </div>
                          )}

                          <time className="message-time" dateTime={message.time.toISOString()}>
                            {message.time.toLocaleTimeString([], {
                              hour: "numeric",
                              minute: "2-digit",
                            })}
                          </time>
                        </div>
                      </article>
                    ))}

                    {busy && (
                      <div className="message-row assistant" aria-live="polite">
                        <div className="message-avatar" aria-hidden="true">
                          <Sparkles size={14} />
                        </div>
                        <div className="message-content">
                          <div className="message-bubble assistant loading-bubble">
                            <LoaderCircle size={15} className="spin" />
                            <span>{loadingText}</span>
                          </div>
                        </div>
                      </div>
                    )}
                  </div>
                </div>

                <div className="composer-dock-wrap">
                  <ChatComposer
                    draft={draft}
                    busy={busy}
                    error={error}
                    statusLabel={statusLabel}
                    quickPrompts={QUICK_PROMPTS}
                    onDraftChange={setDraft}
                    onSubmitMessage={(text, filterId) => void submitMessage(text, filterId)}
                  />
                </div>
              </>
            )}
          </section>
        </main>
      </div>
    </div>
  );
}

export default App;
