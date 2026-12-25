/** The chat of the window.  Use `useObserved` to render it. */
import { ChatWork } from '../shared/chatWork';

const chat = new ChatWork();
let started = false;

export function useChat() {
  if (!started) {
    started = true;
    chat.start();
  }
  return chat;
}
