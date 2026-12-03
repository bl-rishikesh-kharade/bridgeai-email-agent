import React, { useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import {
  AlertTriangle,
  ArrowUp,
  Mail,
  Plus,
  Send,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import type { QuickPromptItem } from "../types";

interface ChatComposerProps {
  draft: string;
  busy: boolean;
  error: string;
  statusLabel: string;
  quickPrompts: QuickPromptItem[];
  centered?: boolean;
  onDraftChange: (value: string) => void;
  onSubmitMessage: (text: string, filterId?: "important_unread") => void;
}

export const ChatComposer: React.FC<ChatComposerProps> = ({
  draft,
  busy,
  error,
  statusLabel,
  quickPrompts,
  centered = false,
  onDraftChange,
  onSubmitMessage,
}) => {
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const plusMenuRef = useRef<HTMLDivElement>(null);
  const [plusOpen, setPlusOpen] = useState(false);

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

  // Close '+' quick-actions menu on outside click or Escape
  useEffect(() => {
    if (!plusOpen) return;

    function handlePointerDown(event: PointerEvent) {
      if (plusMenuRef.current && !plusMenuRef.current.contains(event.target as Node)) {
        setPlusOpen(false);
      }
    }

    function handleKeyDown(event: globalThis.KeyboardEvent) {
      if (event.key === "Escape") {
        setPlusOpen(false);
      }
    }

    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [plusOpen]);

  function handleSubmit(event?: FormEvent) {
    if (event) event.preventDefault();
    if (!draft.trim() || busy) return;
    setPlusOpen(false);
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

      <div className="composer-status-row">
        <span className={`composer-status-label ${busy ? "is-busy" : ""}`}>
          {statusLabel}
        </span>
      </div>

      <div className="composer-box">
        <div className="composer-plus-wrap" ref={plusMenuRef}>
          <button
            type="button"
            className={`composer-plus-button ${plusOpen ? "is-open" : ""}`}
            disabled={busy}
            onClick={() => setPlusOpen((prev) => !prev)}
            title="Quick email actions"
            aria-label="Quick email actions"
            aria-expanded={plusOpen}
            aria-haspopup="menu"
          >
            <Plus size={18} />
          </button>

          {plusOpen && (
            <div className="plus-menu-popover" role="menu" aria-label="Quick email actions">
              {quickPrompts.map((item) => (
                <button
                  key={item.label}
                  type="button"
                  role="menuitem"
                  className="plus-menu-item"
                  disabled={busy}
                  onClick={() => {
                    setPlusOpen(false);
                    onSubmitMessage(item.prompt, item.filterId);
                  }}
                >
                  {item.icon === "important" && <Sparkles size={14} />}
                  {item.icon === "unread" && <Mail size={14} />}
                  {item.icon === "spam" && <AlertTriangle size={14} />}
                  {item.icon === "sent" && <Send size={14} />}
                  <span>{item.label}</span>
                </button>
              ))}
            </div>
          )}
        </div>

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
          {draft.length > 0 && (
            <span className="composer-meta">{draft.length}/4000</span>
          )}
        </div>
      )}
    </form>
  );
};
