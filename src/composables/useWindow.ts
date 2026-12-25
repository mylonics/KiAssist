/** Which page the window shows, and how one page hands something to another. */
import { ref, shallowRef } from 'vue';

export type Page = 'start' | 'chat' | 'parts' | 'design' | 'libraries' | 'settings';
export type SettingsSection = 'assistant' | 'kicad' | 'parts' | 'routing' | 'developers';

const page = ref<Page>('chat');
const section = ref<SettingsSection>('assistant');
/** The provider whose setup is shown first in the settings. */
const provider = ref('');
/** Something that another page wants the assistant to do. */
const request = shallowRef<{ text: string } | null>(null);
/** The call to a model that the log for developers shows. */
const logEntry = shallowRef<{ id: string } | null>(null);

const DEVELOPER = 'kiassist-developer';
/** Shows what is sent to the model and between the windows. */
const forDevelopers = ref(localStorage.getItem(DEVELOPER) === 'on');

export function useWindow() {
  return {
    page, section, provider, request, forDevelopers, logEntry,
    openSettings(at: SettingsSection = 'assistant', about = '') {
      section.value = at;
      provider.value = about;
      page.value = 'settings';
    },
    /** Ask the assistant, in the chat. */
    ask(text: string) {
      request.value = { text };
      page.value = 'chat';
    },
    setForDevelopers(on: boolean) {
      forDevelopers.value = on;
      localStorage.setItem(DEVELOPER, on ? 'on' : 'off');
    },
  };
}
