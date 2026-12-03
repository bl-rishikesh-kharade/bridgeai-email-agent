export type AuthStatus = {
  connected: boolean;
  email?: string | null;
  detail?: string;
  redirect?: string;
};

export type ChatEmailOption = {
  id: string;
  gmail_url?: string | null;
  meeting_url?: string | null;
  subject: string;
  sender: string;
  receiver?: string | null;
  body_snippet?: string | null;
  received_at?: string | null;
  summary?: string | null;
  priority?: "Critical" | "High" | "Medium" | "Low" | null;
};

export type SuggestedChoice = {
  label: string;
  prompt: string;
};

export type ChatResponse = {
  response: string;
  email_options?: ChatEmailOption[];
  suggested_choices?: SuggestedChoice[];
  referenced_email_ids?: string[];
  used_recent_window?: boolean;
  auth_required?: boolean;
  detail?: string;
};

export type Message = {
  id: string;
  role: "user" | "assistant";
  text: string;
  time: Date;
  emailOptions?: ChatEmailOption[];
  suggestedChoices?: SuggestedChoice[];
  referencedEmailIds?: string[];
};

export type QuickPromptItem = {
  label: string;
  prompt: string;
  filterId?: "important_unread";
  icon: "important" | "unread" | "spam" | "sent";
};

export type ChatThread = {
  id: string;
  title: string;
  updatedAt: string;
  messages: Message[];
};

export type ThemeMode = "system" | "light" | "dark";
