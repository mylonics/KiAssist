/** Which page the window shows, and how one page hands something to another. */
import { ref, shallowRef } from 'vue';
import { useChat } from './useChat';

export type Page = 'start' | 'chat' | 'parts' | 'design' | 'libraries' | 'settings';
export type SettingsSection = 'assistant' | 'kicad' | 'parts' | 'routing' | 'developers';

const page = ref<Page>('chat');
const section = ref<SettingsSection>('assistant');
/** The provider whose setup is shown first in the settings. */
const provider = ref('');
/** Counts what other pages asked the assistant, so that the chat shows the reply. */
const asked = ref(0);
/** The call to a model that the log for developers shows. */
const logEntry = shallowRef<{ id: string } | null>(null);

const DEVELOPER = 'kiassist-developer';
/** Shows what is sent to the model and between the windows. */
const forDevelopers = ref(localStorage.getItem(DEVELOPER) === 'on');

export function useWindow() {
  return {
    page, section, provider, asked, forDevelopers, logEntry,
    openSettings(at: SettingsSection = 'assistant', about = '') {
      section.value = at;
      provider.value = about;
      page.value = 'settings';
    },
    /** Ask the assistant, in a chat of its own.  The chat shows *shown* in place of a long *text*. */
    ask(text: string, shown = '') {
      const chat = useChat();
      // While a reply runs it only waits, so the user can go on where they are.
      if (!chat.busy) {
        asked.value += 1;
        page.value = 'chat';
      }
      void chat.ask(text, shown);
    },
    setForDevelopers(on: boolean) {
      forDevelopers.value = on;
      localStorage.setItem(DEVELOPER, on ? 'on' : 'off');
    },
  };
}
