/** What kind of problem a failed reply had, and where it can be solved. */
export interface Failure {
  title: string;
  /** The provider whose settings help. */
  settings?: string;
}

const LIMIT = 'The limit of your plan is reached';
/** The first that matches says it. */
const KINDS: { about: RegExp; title: string; settings?: string }[] = [
  { about: /model not downloaded|no gemma model downloaded/i, title: 'The local model is not downloaded', settings: 'gemma4' },
  { about: /inference engine|llama-server/i, title: 'The engine for local models has a problem', settings: 'gemma4' },
  { about: /context window|context size/i, title: 'The chat is longer than the model can take in' },
  { about: /no api key|no ai provider configured|is not (installed|signed in)|^kiassist needs/i, title: 'No one is set up to answer' },
  { about: /not reachable|connection refused|could not reach/i, title: 'The model’s server does not answer' },
  { about: /\b(usage|rate|quota|hit your)\b.*\blimit|\blimit\b.*\breached/i, title: LIMIT },
];

export function failureOf(error: string, provider = '', isLimit = false): Failure {
  if (isLimit) return { title: LIMIT };
  const kind = KINDS.find(({ about }) => about.test(error.trim()));
  if (!kind) return { title: 'This did not work' };
  return { title: kind.title, settings: kind.settings ?? provider };
}
