/** What the chat and the check need from the window around them: KiAssist's own, or the dock beside KiCad. */
import { inject, provide, type InjectionKey, type Ref } from 'vue';

export interface Around {
  /** The user sees the chat. */
  chatShown: Readonly<Ref<boolean>>;
  /** Shows what is sent to the model. */
  forDevelopers: Readonly<Ref<boolean>>;
  /** Ask the assistant, in a chat of its own.  The chat shows *shown* in place of a long *text*. */
  ask: (text: string, shown?: string) => void;
  /** Show the message box of the chat. */
  openChat: () => void;
  /** Show the settings of the assistant, and there those of *provider*. */
  openSettings: (provider?: string) => void;
  /** Show the symbol that the assistant drew. */
  showDrawn: (name: string) => void;
  /** Work out what the board has to get from the schematic, and show it. */
  draftBoard: () => void;
  /** Show the change that waits for an answer, large. */
  review: () => void;
  /** Show the call to the model that led to a reply. */
  showLog?: (id: string) => void;
}

const AROUND: InjectionKey<Around> = Symbol('around');

export const provideAround = (around: Around) => provide(AROUND, around);

export const useAround = () => inject(AROUND)!;
