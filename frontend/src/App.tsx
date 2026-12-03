import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  LoaderCircle,
  Mail,
  RefreshCw,
  Send,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import Markdown from "react-markdown";

import type {
  AuthStatus,
  ChatEmailOption,
  ChatResponse,
  Message,
  ThemeMode,
} from "./types";
import { Navbar } from "./components/Navbar";
import { SettingsMenu } from "./components/SettingsMenu";
import { EmailCard } from "./components/EmailCard";
import { EmailActionToolbar } from "./components/EmailActionToolbar";
import { ChatComposer } from "./components/ChatComposer";

const SESSION_STORAGE_KEY = "bridgeai_active_chat";
const THEME_STORAGE_KEY = "bridgeai_theme";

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

function loadSessionMessages(): Message[] {
  try {
    const raw = sessionStorage.getItem(SESSION_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      return parsed.map((m) => ({
        ...m,
        time: new Date(m.time),
      }));
    }
  } catch {
    // Ignore parsing errors
  }
  return [];
}

function buildHistoryPayload(messages: Message[]): Array<{ role: string; text: string }> {
  return messages.slice(-6).map((m) => {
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
}

function extractContextEmailIds(messages: Message[]): string[] {
  const latestWithIds = [...messages]
    .reverse()
    .find((m) => m.role === "assistant" && m.referencedEmailIds && m.referencedEmailIds.length > 0);
  return latestWithIds?.referencedEmailIds || [];
}

const STARTER_PROMPTS: Array<{
  label: string;
  prompt: string;
  filterId?: "important_unread";
  icon: "important" | "unread" | "spam" | "sent";
}> = [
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

  const [messages, setMessages] = useState<Message[]>(loadSessionMessages);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadingText, setLoadingText] = useState("Thinking…");
  const [error, setError] = useState("");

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
      themeMeta.setAttribute("content", resolvedTheme === "dark" ? "#09090b" : "#ffffff");
    }
  }, [themeMode, resolvedTheme]);

  useEffect(() => {
    void checkAuth();
  }, []);

  useEffect(() => {
    if (!auth?.connected) return;
    const timer = window.setTimeout(() => {
      void fetch("/api/sync/now", { method: "POST" }).catch(() => {});
    }, 300);
    return () => window.clearTimeout(timer);
  }, [auth?.connected]);

  // Sync messages to browser sessionStorage so Ctrl+R preserves the active chat
  useEffect(() => {
    try {
      if (messages.length > 0) {
        sessionStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(messages));
      } else {
        sessionStorage.removeItem(SESSION_STORAGE_KEY);
      }
    } catch {
      // Ignore quota errors
    }
  }, [messages]);

  // Smoothly scroll internal chat container when messages update
  useEffect(() => {
    const el = chatBodyRef.current;
    if (!el) return;
    if (messages.length > 0 || busy) {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    }
  }, [messages, busy]);

  function handleResetChat() {
    setMessages([]);
    setDraft("");
    setError("");
    setSelectedEmailIds(new Set());
    setMarkedReadIds(new Set());
    try {
      sessionStorage.removeItem(SESSION_STORAGE_KEY);
    } catch {
      // Ignore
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
      setMessages([]);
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

    const historyPayload = buildHistoryPayload(messages);
    const contextEmailIds = extractContextEmailIds(messages);

    setMessages((current) => [
      ...current,
      {
        id: createId(),
        role: "user",
        text: clean,
        time: new Date(),
      },
    ]);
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

      setMessages((current) => [
        ...current,
        {
          id: createId(),
          role: "assistant",
          text: data.response || "I couldn't complete that request.",
          time: new Date(),
          emailOptions: data.email_options,
          suggestedChoices: data.suggested_choices,
          referencedEmailIds: data.referenced_email_ids,
        },
      ]);
    } catch (caught) {
      clearTimeout(timeoutId);
      const isTimeout = caught instanceof Error && caught.name === "AbortError";
      const message = isTimeout
        ? "The request took longer than expected. Please try again."
        : caught instanceof Error
        ? caught.message
        : "The request could not be completed.";
      setError(message);
      setMessages((current) => [
        ...current,
        {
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
        },
      ]);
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
        <header className="topbar auth-topbar">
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

  // Connected Chat Workspace (Top Navbar + Minimal Clean Canvas)
  return (
    <div className="app-shell">
      <Navbar
        email={auth.email}
        busy={busy}
        switchingAccount={switchingAccount}
        hasMessages={messages.length > 0}
        themeMode={themeMode}
        resolvedTheme={resolvedTheme}
        onChangeTheme={setThemeMode}
        onSwitchAccount={() => void switchGoogleAccount()}
        onResetChat={handleResetChat}
      />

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
                  <p>Ask BridgeAI across Inbox, Spam, Sent, and instant summaries.</p>
                </div>

                <ChatComposer
                  draft={draft}
                  busy={busy}
                  error={error}
                  centered
                  onDraftChange={setDraft}
                  onSubmitMessage={(text, filterId) => void submitMessage(text, filterId)}
                />

                <div className="starter-grid">
                  {STARTER_PROMPTS.map((item) => (
                    <button
                      key={item.label}
                      type="button"
                      className="starter-pill"
                      disabled={busy}
                      onClick={() => void submitMessage(item.prompt, item.filterId)}
                    >
                      {item.icon === "important" && <Sparkles size={13} />}
                      {item.icon === "unread" && <Mail size={13} />}
                      {item.icon === "spam" && <AlertTriangle size={13} />}
                      {item.icon === "sent" && <Send size={13} />}
                      <span>{item.label}</span>
                      <ArrowUpRight size={12} className="starter-arrow" />
                    </button>
                  ))}
                </div>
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
                  onDraftChange={setDraft}
                  onSubmitMessage={(text, filterId) => void submitMessage(text, filterId)}
                />
              </div>
            </>
          )}
        </section>
      </main>
    </div>
  );
}

export default App;
