import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUpRight,
  Check,
  Copy,
  LoaderCircle,
  Lock,
  Mail,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  Sparkles,
  Zap,
} from "lucide-react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

import type {
  AuthStatus,
  ChatEmailOption,
  ChatResponse,
  ConversationHistoryResponse,
  Message,
  SyncStatus,
  ThemeMode,
} from "./types";
import { BrandLogo } from "./components/BrandLogo";
import { Navbar } from "./components/Navbar";
import { SettingsMenu } from "./components/SettingsMenu";
import { EmailCard } from "./components/EmailCard";
import { EmailActionToolbar } from "./components/EmailActionToolbar";
import { ChatComposer } from "./components/ChatComposer";

const CONVERSATION_ID_KEY = "bridgeai_conversation_id";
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

function loadOrCreateConversationId(): string {
  try {
    const existing = sessionStorage.getItem(CONVERSATION_ID_KEY);
    if (existing && existing.trim()) {
      return existing.trim();
    }
    const created = createId();
    sessionStorage.setItem(CONVERSATION_ID_KEY, created);
    return created;
  } catch {
    return createId();
  }
}

function persistConversationId(conversationId: string): void {
  try {
    sessionStorage.setItem(CONVERSATION_ID_KEY, conversationId);
  } catch {
    // Ignore storage errors
  }
}

function extractContextEmailIds(messages: Message[]): string[] {
  const latestWithIds = [...messages]
    .reverse()
    .find((m) => m.role === "assistant" && m.referencedEmailIds && m.referencedEmailIds.length > 0);
  return latestWithIds?.referencedEmailIds || [];
}

const STARTER_PROMPTS: Array<{
  label: string;
  subtitle: string;
  prompt: string;
  filterId?: "important_unread";
  icon: "important" | "unread" | "spam" | "sent";
}> = [
  {
    label: "Unread important",
    subtitle: "Priority triage & action items",
    prompt: "Show my unread important emails",
    filterId: "important_unread",
    icon: "important",
  },
  {
    label: "Unread emails",
    subtitle: "Catch up on recent messages",
    prompt: "Show my unread emails",
    icon: "unread",
  },
  {
    label: "Check spam",
    subtitle: "Inspect filtered senders",
    prompt: "Show me emails in spam",
    icon: "spam",
  },
  {
    label: "Sent recently",
    subtitle: "Track outgoing threads",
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

  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [syncing, setSyncing] = useState(false);

  const [conversationId, setConversationId] = useState<string>(loadOrCreateConversationId);
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadingText, setLoadingText] = useState("Thinking…");
  const [error, setError] = useState("");
  const [copiedMessageId, setCopiedMessageId] = useState<string | null>(null);
  const [showScrollDown, setShowScrollDown] = useState(false);

  const [selectedEmailIds, setSelectedEmailIds] = useState<Set<string>>(new Set());
  const [markedReadIds, setMarkedReadIds] = useState<Set<string>>(new Set());
  const [markingRead, setMarkingRead] = useState(false);

  const [themeMode, setThemeMode] = useState<ThemeMode>(loadThemeMode);
  const [systemDark, setSystemDark] = useState<boolean>(getSystemPrefersDark);

  const resolvedTheme: "light" | "dark" =
    themeMode === "system" ? (systemDark ? "dark" : "light") : themeMode;

  const chatBodyRef = useRef<HTMLDivElement>(null);
  const abortControllerRef = useRef<AbortController | null>(null);
  const userAbortedRef = useRef(false);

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
      themeMeta.setAttribute("content", resolvedTheme === "dark" ? "#080d1a" : "#f5f8ff");
    }
  }, [themeMode, resolvedTheme]);

  useEffect(() => {
    void checkAuth();
  }, []);

  const fetchSyncStatus = useCallback(async () => {
    try {
      const response = await fetch("/api/sync/status", { cache: "no-store" });
      if (response.ok) {
        const data = (await response.json()) as SyncStatus;
        setSyncStatus(data);
      }
    } catch {
      // Non-critical status check
    }
  }, []);

  const triggerSyncNow = useCallback(async () => {
    if (syncing) return;
    setSyncing(true);
    try {
      const response = await fetch("/api/sync/now", { method: "POST" });
      if (response.ok) {
        const data = await response.json();
        setSyncStatus((prev) => ({
          indexed_count: Number(data.indexed_count ?? prev?.indexed_count ?? 0),
          backfill_completed: Boolean(data.backfill_completed ?? prev?.backfill_completed),
          last_synced_at: new Date().toISOString(),
        }));
      }
    } catch {
      // Ignore transient network errors during background sync
    } finally {
      setSyncing(false);
    }
  }, [syncing]);

  useEffect(() => {
    if (!auth?.connected) return;
    void fetchSyncStatus();
    const timer = window.setTimeout(() => {
      void triggerSyncNow();
    }, 300);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [auth?.connected]);

  // Reload active conversation messages from PostgreSQL on Ctrl+R or login
  useEffect(() => {
    if (!auth?.connected || !conversationId) return;
    let cancelled = false;
    (async () => {
      try {
        const response = await fetch(`/agent/conversations/${encodeURIComponent(conversationId)}`, {
          cache: "no-store",
        });
        if (!response.ok || cancelled) return;
        const data = (await response.json()) as ConversationHistoryResponse;
        if (cancelled || !Array.isArray(data.messages) || data.messages.length === 0) return;
        const restored: Message[] = data.messages.map((m) => ({
          id: m.id,
          role: m.role,
          text: m.text,
          time: m.created_at ? new Date(m.created_at) : new Date(),
          emailOptions: m.email_options && m.email_options.length > 0 ? m.email_options : undefined,
          suggestedChoices: m.suggested_choices && m.suggested_choices.length > 0 ? m.suggested_choices : undefined,
          referencedEmailIds: m.referenced_email_ids && m.referenced_email_ids.length > 0 ? m.referenced_email_ids : undefined,
        }));
        setMessages((prev) => (prev.length === 0 ? restored : prev));
      } catch {
        // Non-fatal history restore error
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [auth?.connected, conversationId]);

  // Smoothly scroll internal chat container when messages update
  useEffect(() => {
    const el = chatBodyRef.current;
    if (!el) return;
    if (messages.length > 0 || busy) {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
      setShowScrollDown(false);
    }
  }, [messages, busy]);

  function handleChatScroll() {
    const el = chatBodyRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    setShowScrollDown(distanceFromBottom > 140);
  }

  function scrollToBottom() {
    const el = chatBodyRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }

  function handleResetChat() {
    const nextConversationId = createId();
    persistConversationId(nextConversationId);
    setConversationId(nextConversationId);
    setMessages([]);
    setDraft("");
    setError("");
    setSelectedEmailIds(new Set());
    setMarkedReadIds(new Set());
    setShowScrollDown(false);
  }

  async function handleClearMemory(): Promise<boolean> {
    try {
      const response = await fetch("/agent/memory/clear", { method: "POST" });
      return response.ok;
    } catch {
      return false;
    }
  }

  async function handleCopyMessage(messageId: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedMessageId(messageId);
      window.setTimeout(() => {
        setCopiedMessageId((current) => (current === messageId ? null : current));
      }, 2000);
    } catch {
      // Clipboard unavailable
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
      const nextConversationId = createId();
      persistConversationId(nextConversationId);
      setConversationId(nextConversationId);
      setMessages([]);
      setDraft("");
      setAuthError("");
      setSyncStatus(null);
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
    setError("");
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
      } else {
        setError(data.detail || "Could not mark selected emails as read.");
      }
    } catch {
      setError("Could not mark selected emails as read. Please try again.");
    } finally {
      setMarkingRead(false);
    }
  }

  function stopGenerating() {
    if (!abortControllerRef.current) return;
    userAbortedRef.current = true;
    abortControllerRef.current.abort();
  }

  async function submitMessage(text: string, filterId?: "important_unread") {
    const clean = text.trim();
    if (!clean || busy) return;
    setError("");

    if (filterId === "important_unread") {
      setLoadingText("Fetching unread important emails…");
    } else {
      setLoadingText("Thinking…");
    }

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
    abortControllerRef.current = abortController;
    userAbortedRef.current = false;
    const timeoutId = window.setTimeout(() => abortController.abort(), 90000);

    let browserTimezone: string | undefined;
    try {
      browserTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    } catch {
      browserTimezone = undefined;
    }
    const tzOffsetMinutes = -new Date().getTimezoneOffset();

    try {
      const response = await fetch("/agent/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: clean,
          conversation_id: conversationId,
          filter_id: filterId,
          context_email_ids: contextEmailIds,
          timezone: browserTimezone,
          tz_offset_minutes: tzOffsetMinutes,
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
            setMessages((current) => [
              ...current,
              {
                id: createId(),
                role: "assistant",
                text: "Your Gmail session was refreshed. Tap Retry below to run your request.",
                time: new Date(),
                isError: true,
                retryPrompt: clean,
                retryFilterId: filterId,
              },
            ]);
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
      const wasStopped = userAbortedRef.current;
      const isTimeout = !wasStopped && caught instanceof Error && caught.name === "AbortError";

      if (wasStopped) {
        setMessages((current) => [
          ...current,
          {
            id: createId(),
            role: "assistant",
            text: "Stopped generating.",
            time: new Date(),
            isError: true,
            retryPrompt: clean,
            retryFilterId: filterId,
          },
        ]);
        return;
      }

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
              ? "The request timed out while fetching from Gmail. Tap Retry below to try again."
              : "The request timed out waiting for the AI response. Tap Retry below to try again."
            : message.includes("504")
            ? "The server timed out while processing your request. Tap Retry below to try again."
            : "I couldn't complete that request right now. Tap Retry below to try again.",
          time: new Date(),
          isError: true,
          retryPrompt: clean,
          retryFilterId: filterId,
        },
      ]);
    } finally {
      clearTimeout(timeoutId);
      abortControllerRef.current = null;
      userAbortedRef.current = false;
      setBusy(false);
    }
  }

  // Initial auth loading state
  if (checkingAuth) {
    return (
      <div className="auth-screen auth-loading">
        <div className="auth-loading-inner">
          <span className="brand-mark auth-loading-logo">
            <BrandLogo size={28} />
          </span>
          <div className="auth-loading-status">
            <LoaderCircle size={15} className="spin" />
            <span>Connecting workspace…</span>
          </div>
        </div>
      </div>
    );
  }

  // Disconnected / Login screen
  if (!auth?.connected) {
    return (
      <div className="auth-screen">
        <header className="topbar auth-topbar">
          <a className="brand" href="/" aria-label="BridgeAI by BridgeLabz home">
            <span className="brand-mark">
              <BrandLogo size={22} />
            </span>
            <span className="brand-text">
              <strong>BridgeAI</strong>
              <span>by BridgeLabz</span>
            </span>
          </a>
          <div className="topbar-right">
            <SettingsMenu
              themeMode={themeMode}
              onChangeTheme={setThemeMode}
              placement="bottom"
            />
          </div>
        </header>
        <main className="auth-main">
          <section className="auth-card">
            <div className="auth-card-badge">
              <span className="brand-dots" aria-hidden="true">
                <i className="dot-orange" />
                <i className="dot-blue" />
                <i className="dot-amber" />
                <i className="dot-green" />
              </span>
              <span>BridgeLabz Workspace</span>
            </div>
            <h1>Connect your Gmail</h1>
            <p className="auth-subtitle">
              Turn inbox noise into clear next steps — surface key threads, summarize updates, and get instant answers.
            </p>

            <ul className="auth-features">
              <li>
                <span className="auth-feature-icon tone-blue"><Zap size={13} /></span>
                <span>Priority insights &amp; meeting link detection</span>
              </li>
              <li>
                <span className="auth-feature-icon tone-orange"><Search size={13} /></span>
                <span>Smart search across Inbox, Sent, and Spam</span>
              </li>
              <li>
                <span className="auth-feature-icon tone-green"><Lock size={13} /></span>
                <span>Encrypted OAuth · Read-only Gmail protection</span>
              </li>
            </ul>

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
              <span>{connecting ? "Connecting…" : "Continue with Google"}</span>
            </button>

            <button
              className="auth-refresh"
              type="button"
              onClick={() => void checkAuth()}
              disabled={connecting}
            >
              <RefreshCw size={12} />
              <span>Check connection again</span>
            </button>
          </section>
        </main>
      </div>
    );
  }

  // Connected Chat Workspace
  return (
    <div className="app-shell">
      <Navbar
        email={auth.email}
        busy={busy}
        switchingAccount={switchingAccount}
        hasMessages={messages.length > 0}
        themeMode={themeMode}
        syncStatus={syncStatus}
        syncing={syncing}
        onChangeTheme={setThemeMode}
        onSyncNow={() => void triggerSyncNow()}
        onClearMemory={handleClearMemory}
        onSwitchAccount={() => void switchGoogleAccount()}
        onResetChat={handleResetChat}
      />

      <main className="workspace-shell">
        <section
          className={`chat-stage ${messages.length === 0 ? "is-empty" : "has-messages"}`}
          aria-label="Email Agent conversation"
        >
          {messages.length === 0 ? (
            <div className="empty-state">
              <div className="empty-hero">
                <div className="hero-badge">
                  <span className="brand-dots" aria-hidden="true">
                    <i className="dot-orange" />
                    <i className="dot-blue" />
                    <i className="dot-amber" />
                    <i className="dot-green" />
                  </span>
                  <span>BridgeAI · BridgeLabz Workspace</span>
                </div>
                <h1>Turn inbox noise into clear next steps.</h1>
                <p>Instant summaries, smart search, and priority insights on demand.</p>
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
                    className={`starter-card tone-${item.icon}`}
                    disabled={busy}
                    onClick={() => void submitMessage(item.prompt, item.filterId)}
                  >
                    <span className="starter-card-icon">
                      {item.icon === "important" && <Sparkles size={15} />}
                      {item.icon === "unread" && <Mail size={15} />}
                      {item.icon === "spam" && <AlertTriangle size={15} />}
                      {item.icon === "sent" && <Send size={15} />}
                    </span>
                    <span className="starter-card-copy">
                      <strong>{item.label}</strong>
                      <span>{item.subtitle}</span>
                    </span>
                    <ArrowUpRight size={14} className="starter-arrow" />
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <>
              <div className="chat-body" ref={chatBodyRef} onScroll={handleChatScroll}>
                <div className="message-list">
                  {messages.map((message, idx) => (
                    <article className={`message-row ${message.role}`} key={message.id}>
                      {message.role === "assistant" && (
                        <div className="message-avatar" aria-hidden="true">
                          <BrandLogo size={16} />
                        </div>
                      )}
                      <div className="message-content">
                        <div className={`message-bubble ${message.role}`}>
                          {message.role === "assistant" ? (
                            <div className="markdown-content">
                              <Markdown remarkPlugins={[remarkGfm]}>{message.text}</Markdown>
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

                        <div className="message-footer-row">
                          <time className="message-time tabular-nums" dateTime={message.time.toISOString()}>
                            {message.time.toLocaleTimeString([], {
                              hour: "numeric",
                              minute: "2-digit",
                            })}
                          </time>

                          {message.role === "assistant" && (
                            <button
                              type="button"
                              className="copy-message-button"
                              onClick={() => void handleCopyMessage(message.id, message.text)}
                              title="Copy response"
                              aria-label="Copy response"
                            >
                              {copiedMessageId === message.id ? (
                                <>
                                  <Check size={11} />
                                  <span>Copied</span>
                                </>
                              ) : (
                                <>
                                  <Copy size={11} />
                                  <span>Copy</span>
                                </>
                              )}
                            </button>
                          )}

                          {message.role === "assistant" && message.isError && message.retryPrompt && (
                            <button
                              type="button"
                              className="retry-message-button"
                              disabled={busy}
                              onClick={() => void submitMessage(message.retryPrompt!, message.retryFilterId)}
                              title="Retry last request"
                              aria-label="Retry last request"
                            >
                              <RotateCcw size={11} />
                              <span>Retry</span>
                            </button>
                          )}
                        </div>
                      </div>
                    </article>
                  ))}

                  {busy && (
                    <div className="message-row assistant" aria-live="polite">
                      <div className="message-avatar is-pulsing" aria-hidden="true">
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
                {showScrollDown && (
                  <button
                    type="button"
                    className="scroll-bottom-button"
                    onClick={scrollToBottom}
                    aria-label="Scroll to latest messages"
                    title="Scroll to latest"
                  >
                    <ArrowDown size={14} />
                    <span>Latest</span>
                  </button>
                )}

                <ChatComposer
                  draft={draft}
                  busy={busy}
                  error={error}
                  onDraftChange={setDraft}
                  onSubmitMessage={(text, filterId) => void submitMessage(text, filterId)}
                  onStop={stopGenerating}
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
