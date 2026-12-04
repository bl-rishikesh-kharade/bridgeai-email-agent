import React, { useEffect, useRef } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { ArrowUp, Inbox, ListChecks, ShieldCheck, Sparkles, Square } from "lucide-react";

interface ChatComposerProps {
  draft: string;
  busy: boolean;
  error: string;
  centered?: boolean;
  onDraftChange: (value: string) => void;
  onSubmitMessage: (text: string, filterId?: "important_unread") => void;
  onStop?: () => void;
}

const DOCKED_SHORTCUTS: Array<{
  label: string;
  prompt: string;
  filterId?: "important_unread";
  icon: "important" | "action" | "inbox";
}> = [
  {
    label: "Unread important",
    prompt: "Show my unread important emails",
    filterId: "important_unread",
    icon: "important",
  },
  {
    label: "Needs reply",
    prompt: "Which emails need my reply or action?",
    icon: "action",
  },
  {
    label: "Recent inbox",
    prompt: "Summarize my latest inbox emails",
    icon: "inbox",
  },
];

export const ChatComposer: React.FC<ChatComposerProps> = ({
  draft,
  busy,
  error,
  centered = false,
  onDraftChange,
  onSubmitMessage,
  onStop,
}) => {
  const inputRef = useRef<HTMLTextAreaElement>(null);

  // Only autofocus on pointer-fine desktop devices so mobile virtual keyboards don't pop up unexpectedly
  useEffect(() => {
    if (!busy && inputRef.current && window.matchMedia?.("(pointer: fine)").matches) {
      inputRef.current.focus();
    }
  }, [busy]);

  // Smoothly auto-resize textarea height with content
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 144)}px`;
  }, [draft]);

  function handleSubmit(event?: FormEvent) {
    if (event) event.preventDefault();
    if (!draft.trim() || busy) return;
    onSubmitMessage(draft);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      handleSubmit();
    }
  }

  return (
    <form
      className={`composer ${centered ? "composer-centered" : "composer-docked"}`}
      onSubmit={handleSubmit}
    >
      {error && (
        <div className="inline-error" role="status">
          {error}
        </div>
      )}

      {!centered && (
        <div className="composer-shortcuts">
          {DOCKED_SHORTCUTS.map((item) => (
            <button
              key={item.label}
              className="shortcut-chip"
              type="button"
              disabled={busy}
              onClick={() => onSubmitMessage(item.prompt, item.filterId)}
            >
              {item.icon === "important" && <Sparkles size={12} />}
              {item.icon === "action" && <ListChecks size={12} />}
              {item.icon === "inbox" && <Inbox size={12} />}
              <span>{item.label}</span>
            </button>
          ))}
        </div>
      )}

      <div className="composer-box">
        <textarea
          ref={inputRef}
          value={draft}
          onChange={(e) => onDraftChange(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Ask anything about your emails…"
          rows={1}
          maxLength={4000}
          disabled={busy}
          aria-label="Message your Email Agent"
        />
        {busy && onStop ? (
          <button
            className="send-button stop-button"
            type="button"
            onClick={onStop}
            title="Stop generating"
            aria-label="Stop generating"
          >
            <Square size={13} fill="currentColor" strokeWidth={2} />
          </button>
        ) : (
          <button
            className="send-button"
            type="submit"
            disabled={busy || !draft.trim()}
            title="Send message (Enter)"
            aria-label="Send message"
          >
            <ArrowUp size={16} strokeWidth={2.2} />
          </button>
        )}
      </div>

      {!centered && (
        <div className="composer-foot">
          <span className="privacy-inline">
            <ShieldCheck size={12} />
            <span>Lightweight summary index · Raw emails stay in Gmail</span>
          </span>
          <span className="composer-meta tabular-nums">
            <span className="keyboard-hint">Enter to send · Shift+Enter new line</span>
            {draft.length > 200 && <span> · {draft.length}/4000</span>}
          </span>
        </div>
      )}
    </form>
  );
};
