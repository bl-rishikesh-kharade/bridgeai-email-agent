import React, { useEffect, useRef } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { ArrowUp, Mail, ShieldCheck } from "lucide-react";

interface ChatComposerProps {
  draft: string;
  busy: boolean;
  error: string;
  centered?: boolean;
  onDraftChange: (value: string) => void;
  onSubmitMessage: (text: string, filterId?: "important_unread") => void;
}

const IMPORTANT_PROMPT = "Show my unread important emails";

export const ChatComposer: React.FC<ChatComposerProps> = ({
  draft,
  busy,
  error,
  centered = false,
  onDraftChange,
  onSubmitMessage,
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
          <button
            className="shortcut-chip important-chip"
            type="button"
            disabled={busy}
            onClick={() => onSubmitMessage(IMPORTANT_PROMPT, "important_unread")}
            title="Filter and summarize unread important emails"
          >
            <Mail size={13} />
            <span>Unread important</span>
          </button>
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
        <button
          className="send-button"
          type="submit"
          disabled={busy || !draft.trim()}
          title="Send message"
          aria-label="Send message"
        >
          <ArrowUp size={16} />
        </button>
      </div>

      {!centered && (
        <div className="composer-foot">
          <span className="privacy-inline">
            <ShieldCheck size={12} />
            <span>Lightweight summary index only · Raw emails stay in Gmail</span>
          </span>
          <span className="composer-meta">
            <span className="keyboard-hint">Enter to send · </span>
            {draft.length > 0 && <span>{draft.length}/4000</span>}
          </span>
        </div>
      )}
    </form>
  );
};
