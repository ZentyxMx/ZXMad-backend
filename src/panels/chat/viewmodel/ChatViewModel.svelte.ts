import { newId } from '../../../lib/ids';
import type { ChatService } from '../../../services/ChatService';
import { readAttachment, withAttachments, type AttachmentError, type TextAttachment } from '../model/attachments';
import { applyChatEvent, parseChatEvent, pendingAssistant, toTurns, userMessage, type ChatMessage } from '../model/conversation';
import { bump, type Inflow } from '../model/stream';

export class ChatViewModel {
  messages = $state<ChatMessage[]>([]);
  draft = $state('');
  useProject = $state(true);
  web = $state(true);
  attachments = $state<TextAttachment[]>([]);
  attachmentError = $state<AttachmentError | null>(null);
  inflow = $state<Inflow>({ level: 0, at: 0 });

  #service: ChatService;
  #now: () => number;
  #conversation = newId('chat');

  constructor(service: ChatService, now: () => number = () => Date.now()) {
    this.#service = service;
    this.#now = now;
  }

  get streaming(): boolean {
    return this.messages.some((m) => m.status === 'streaming');
  }

  get provider(): string | null {
    const last = this.messages[this.messages.length - 1];
    return last?.role === 'assistant' ? last.provider : null;
  }

  get canSend(): boolean {
    return !this.streaming && (this.draft.trim().length > 0 || this.attachments.length > 0);
  }

  async addFiles(files: File[]): Promise<void> {
    this.attachmentError = null;
    for (const file of files) {
      const result = await readAttachment(file, this.attachments.length, newId('file'));
      if (typeof result === 'string') {
        this.attachmentError = result;
      } else {
        this.attachments = [...this.attachments, result];
      }
    }
  }

  removeAttachment(id: string): void {
    this.attachments = this.attachments.filter((a) => a.id !== id);
  }

  async send(): Promise<void> {
    if (!this.canSend) return;
    const text = withAttachments(this.draft.trim(), this.attachments);
    const user = userMessage(newId('m'), text);
    const reply = pendingAssistant(newId('m'));
    const turns = toTurns([...this.messages, user]);
    this.messages = [...this.messages, user, reply];
    this.draft = '';
    this.attachments = [];
    const update = (raw: unknown) => {
      const e = parseChatEvent(raw);
      if (!e) return;
      if (e.type === 'delta') this.inflow = bump(this.inflow, e.text.length, this.#now());
      this.messages = this.messages.map((m) => (m.id === reply.id ? applyChatEvent(m, e) : m));
    };
    try {
      await this.#service.send(
        { id: this.#conversation, messages: turns, useProject: this.useProject, web: this.web },
        update,
      );
    } catch (err) {
      update({ type: 'error', message: err instanceof Error ? err.message : String(err), noProviders: false });
    }
    // A turn that ended without a final event is closed as an error.
    this.messages = this.messages.map((m) =>
      m.id === reply.id && m.status === 'streaming' ? { ...m, status: 'error', error: m.error ?? 'interrupted' } : m,
    );
  }

  async cancel(): Promise<void> {
    if (this.streaming) await this.#service.cancel(this.#conversation);
  }

  clear(): void {
    if (this.streaming) return;
    this.messages = [];
    this.#conversation = newId('chat');
  }

  /** Text of the last user message, to hand the request over to MAD. */
  lastUserText(): string {
    for (let i = this.messages.length - 1; i >= 0; i--) {
      const m = this.messages[i];
      if (m?.role === 'user') return m.text;
    }
    return this.draft;
  }
}
