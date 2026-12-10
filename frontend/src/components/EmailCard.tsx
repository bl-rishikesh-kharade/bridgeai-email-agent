import React from "react";
import { Check, CheckCircle2, ExternalLink, Video } from "lucide-react";
import type { ChatEmailOption } from "../types";

interface EmailCardProps {
  email: ChatEmailOption;
  isSelected: boolean;
  isMarkedRead: boolean;
  onToggleSelect: (id: string) => void;
}

function parseSender(rawSender: string): {
  displayName: string;
  address: string;
  initials: string;
} {
  const trimmed = (rawSender || "Unknown").trim();
  const angleMatch = trimmed.match(/^"?([^"<]+?)"?\s*<([^>]+)>$/);
  const displayName = angleMatch ? angleMatch[1].trim() : trimmed;
  const address = angleMatch ? angleMatch[2].trim() : "";

  const baseForInitials = displayName.replace(/[@._+-]+/g, " ").trim();
  const words = baseForInitials.split(/\s+/).filter(Boolean);
  const initials =
    words.length >= 2
      ? `${words[0][0]}${words[1][0]}`.toUpperCase()
      : (baseForInitials[0] || "M").toUpperCase();

  return { displayName, address, initials };
}

function renderLinkifiedText(text: string) {
  const urlRegex = /(https?:\/\/[^\s]+)/g;
  const trailingPunctRegex = /[.,);!?]+$/;
  const parts = text.split(urlRegex);
  return parts.map((part, index) => {
    if (/^https?:\/\/[^\s]+$/.test(part)) {
      const cleanUrl = part.replace(trailingPunctRegex, "");
      const trailing = part.slice(cleanUrl.length);
      if (!cleanUrl) return part;
      return (
        <React.Fragment key={index}>
          <a
            href={cleanUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="email-inline-link"
          >
            {cleanUrl}
          </a>
          {trailing}
        </React.Fragment>
      );
    }
    return part;
  });
}

function formatReceivedDate(dateStr?: string | null): string {
  if (!dateStr) return "";
  try {
    const date = new Date(dateStr);
    if (Number.isNaN(date.getTime())) return "";
    const now = new Date();
    const sameDay = date.toDateString() === now.toDateString();
    const yesterday = new Date(now);
    yesterday.setDate(now.getDate() - 1);
    const timePart = date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

    if (sameDay) return `Today, ${timePart}`;
    if (date.toDateString() === yesterday.toDateString()) return `Yesterday, ${timePart}`;
    return date.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  } catch {
    return "";
  }
}

function getAvatarToneIndex(seed: string): number {
  let hash = 0;
  for (let i = 0; i < seed.length; i += 1) {
    hash = (hash * 31 + seed.charCodeAt(i)) >>> 0;
  }
  return hash % 5;
}

export const EmailCard: React.FC<EmailCardProps> = ({
  email,
  isSelected,
  isMarkedRead,
  onToggleSelect,
}) => {
  const formattedDate = formatReceivedDate(email.received_at);
  const { displayName, address, initials } = parseSender(email.sender);
  const priorityClass = email.priority ? `priority-${email.priority.toLowerCase()}` : "";
  const avatarToneClass = `avatar-tone-${getAvatarToneIndex(displayName || email.sender)}`;
  const actionItems = (email.action_items || []).slice(0, 2);

  return (
    <div
      className={`email-option ${priorityClass} ${isMarkedRead ? "is-read-marked" : ""} ${
        isSelected && !isMarkedRead ? "is-selected" : ""
      }`}
    >
      <div className="email-option-header">
        <div className="email-option-sender-group">
          <div className="email-option-left">
            {isMarkedRead ? (
              <span className="marked-read-badge" title="Marked as read">
                <Check size={11} /> Read
              </span>
            ) : (
              <input
                type="checkbox"
                className="custom-checkbox"
                checked={isSelected}
                onChange={() => onToggleSelect(email.id)}
                aria-label={`Select ${email.subject}`}
              />
            )}
          </div>

          <span className={`sender-avatar ${avatarToneClass}`} aria-hidden="true">
            {initials}
          </span>

          <div className="sender-identity">
            <span className="sender-name">{displayName}</span>
            {address && <span className="sender-address">{address}</span>}
          </div>
        </div>

        <div className="email-option-header-right">
          {email.priority && (
            <span className={`priority-badge ${priorityClass}`}>{email.priority}</span>
          )}
          {formattedDate && <span className="email-option-date tabular-nums">{formattedDate}</span>}
        </div>
      </div>

      <div className="email-option-body">
        <strong className="email-option-subject">{email.subject}</strong>
        {email.summary && (
          <div className="email-option-summary">{renderLinkifiedText(email.summary)}</div>
        )}
        {actionItems.length > 0 && (
          <div className="email-action-items">
            {actionItems.map((item, idx) => (
              <span key={idx} className="email-action-tag">
                <CheckCircle2 size={11} />
                <span>{item}</span>
              </span>
            ))}
          </div>
        )}
      </div>

      {(email.meeting_url || email.gmail_url) && (
        <div className="email-option-footer">
          {email.meeting_url && (
            <a
              href={email.meeting_url}
              target="_blank"
              rel="noopener noreferrer"
              className="email-action-link email-join-link"
              title="Join video conference call"
            >
              <Video size={13} />
              <span>Join meeting</span>
            </a>
          )}
          {email.gmail_url && (
            <a
              href={email.gmail_url}
              target="_blank"
              rel="noopener noreferrer"
              className="email-action-link email-view-link"
              title="Open in Gmail"
            >
              <span>Open in Gmail</span>
              <ExternalLink size={12} />
            </a>
          )}
        </div>
      )}
    </div>
  );
};
