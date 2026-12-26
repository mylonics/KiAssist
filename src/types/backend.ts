/** What KiAssist's backend offers and sends (python-lib/kiassist_utils/main.py, server.py). */

export interface KiCadInstance {
  socket_path: string;
  project_name: string;
  display_name: string;
  version: string;
  project_path: string;
  pcb_path: string;
  schematic_path: string;
  pcb_open: boolean;
  schematic_open: boolean;
  /** KiCad waits for a dialog and does not answer. */
  busy?: boolean;
}

export interface RecentProject {
  path: string;
  name: string;
  last_opened: string;
  pcb_path?: string;
  schematic_path?: string;
}

export interface ApiResult {
  success: boolean;
  error?: string;
  warning?: string;
  cancelled?: boolean;
  /** Canonical provider id applied (set_provider/set_secondary_model). */
  provider?: string;
  /** Canonical model id applied (set_provider/set_secondary_model). */
  model?: string;
}

export interface SendMessageResult extends ApiResult {
  response?: string;
}

/** A single tool call executed during a stream (persisted on the message). */
export interface StreamToolEntry {
  name: string;
  label: string;
  arguments: Record<string, unknown>;
  /** Missing in chats of earlier versions. */
  running?: boolean;
  /** What a running one is doing right now, such as "Running ERC on the change". */
  stage?: string;
  /** Of a running one, for how long it does already. */
  duration_ms: number;
  /** When a running one began, by the clock of this window. */
  since?: number;
  is_error: boolean;
  /** The result in a few words.  Missing in chats of earlier versions. */
  result?: string;
  content_summary: string;
  /** What can be opened beside the chat. */
  shows?: ShownSheet | ShownSimulation;
}

/** Pages of a datasheet that the assistant read. */
export interface ShownSheet {
  datasheet: string;
  title: string;
  /** The best answer first. */
  pages: number[];
  /** How many pages it has. */
  of: number;
}

export interface ShownSimulation {
  simulation: string;
  title: string;
}

/** A page of a datasheet, with what was read on it marked. */
export interface SheetPage {
  id: string;
  title: string;
  /** Where it is in the web, or empty. */
  address: string;
  page: number;
  pages: number;
  picture: DraftPicture;
}

export interface Simulation {
  analysis: 'transient' | 'ac';
  summary: string[];
  assumed: string[];
  left_out: string[];
  uncertain: string[];
  /** By net or `I(NET)`: seconds and value, or hertz, dB and degrees. */
  curves: Record<string, number[][]>;
}

/** One change the assistant wants to make. */
export interface ApprovalChange {
  tool: string;
  summary: string;
  access: 'read' | 'write' | 'delete';
  paths: string[];
  arguments: Record<string, unknown>;
  /** What would change in the design, when this places a draft. */
  draft?: DraftSummary | null;
  /** Once the user left something out: every change, and the numbers of those. */
  all_changes?: string[];
  skipped?: number[];
}

export interface DraftIssue {
  severity: string;
  message: string;
  items: string[];
}

/** An edit that was worked out on a copy of the design. */
export interface DesignIssue {
  severity: string;
  message: string;
  fix: string;
}

export interface DraftSummary {
  draft_id: string;
  file: string;
  /** One sentence per change. */
  changes: string[];
  /** One sentence per pin whose net is different. */
  nets: string[];
  warnings: string[];
  check: 'ERC' | 'DRC';
  /** The last entry may be text such as "3 more". */
  new_issues: (DraftIssue | string)[];
  /** New findings of a kind that the design is full of already, such as "3 x Symbol pin or wire end off connection grid". */
  usual_issues?: string[];
  /** What KiAssist's own rules find that was not there before, such as an LED without a resistor. */
  design_issues?: DesignIssue[];
  /** How the changes came about: what was assumed or calculated, and from which source. */
  about?: string[];
  /** What the change makes hard to read, such as texts on top of each other. */
  hard_to_read?: string[];
  fixed_issues: string[];
  issue_count: number;
  /** Changes that the user did not want. */
  left_out: string[];
  /** The only nets that may change, as the assistant announced them; `null` when it did not. */
  only_nets?: string[] | null;
  /** Single changes can be left out. */
  can_skip: boolean;
  /** "open" or "files" once it is in the design, by where it was placed. */
  state: 'draft' | 'open' | 'files' | 'undone';
  /** Only from `get_draft`. */
  pictures?: DraftPicture[];
}

export interface DraftMark {
  kind: 'added' | 'changed' | 'removed' | 'read';
  x: number;
  y: number;
  width: number;
  height: number;
}

/** One sheet or board. All lengths are millimetres from the page corner. */
export interface DraftPicture {
  title: string;
  /** Of a board, which KiCad draws on a dark background. */
  board?: boolean;
  image: string;
  width: number;
  height: number;
  /** The part of the page worth showing: left, top, width, height. */
  view: [number, number, number, number];
  marks: DraftMark[];
}

/** Changes waiting for the user's answer. */
export interface ApprovalRequest {
  id: string;
  changes: ApprovalChange[];
  /** False when every change would ask again anyway (removals). */
  can_allow_edits: boolean;
}

export type ApprovalDecision = 'allow' | 'allow_edits' | 'deny';

/** A comment on a picture of a draft.  The place is in millimetres from the page corner. */
export interface PictureComment {
  title: string;
  x: number;
  y: number;
  text: string;
}

/** A question of the assistant, with answers to choose from. */
export interface AskedQuestion {
  question: string;
  why: string;
  options: { label: string; description: string }[];
  /** What the assistant uses when the user skips the question. */
  default: string;
  several: boolean;
}

export interface PlanStep {
  text: string;
  state: 'open' | 'doing' | 'done' | 'skipped';
  note: string;
}

export interface Plan {
  id: string;
  title: string;
  agreed: boolean;
  steps: PlanStep[];
  assumptions: string[];
}

/** What a run asks the user, besides changes to allow. */
export type RunQuestion =
  | { id: string; kind: 'question'; questions: AskedQuestion[] }
  | { id: string; kind: 'plan'; plan: Plan }
  | { id: string; kind: 'budget'; steps: number };

/** For questions `answers`, with "" for a skipped one or `null` for all; else `decision`. */
export type RunAnswer = { answers: string[] | null } | { decision: ApprovalDecision; reason?: string };

/** What the user added and the assistant has not got yet. */
export interface Correction {
  id: string;
  text: string;
  /** The labels of files and findings that go with it. */
  added: string[];
}

/** A reply in the order it came.  `user` is what the user added, `note` is from KiAssist itself. */
export type RunPart = { type: 'text' | 'user' | 'note'; text: string; added?: string[] } | { type: 'tool'; index: number };

/** One reply of the model, as `Run.snapshot()` in runs.py. */
export interface RunState {
  stream_id: string;
  session_id: string;
  /** It answers a question beside another reply, and only reads. */
  side: boolean;
  provider: string;
  model: string;
  user_text: string;
  /** What was selected in KiCad, in a few words. */
  selection: string;
  /** Pictures sent with the message, as `data:` URLs. */
  images: string[];
  /** What else was sent with it, by its label. */
  added: string[];
  /** History entry from which on this run replaced everything. */
  replaces: string | null;
  user_message_id: string | null;
  assistant_message_id: string | null;
  text: string;
  thinking: string;
  /** What it thinks right now, since its last text or step.  Kept by the window. */
  thought?: string;
  parts: RunPart[];
  tool_history: StreamToolEntry[];
  activity: string | null;
  activity_ms: number;
  approval: ApprovalRequest | null;
  question: RunQuestion | null;
  plan: Plan | null;
  corrections: Correction[];
  usage: Record<string, number>;
  context_window: number;
  log_id: string | null;
  /** How long it took, without the time it waited for the user. */
  worked_ms: number;
  error: string | null;
  /** When the limit that stopped it is over, in seconds since 1970. */
  resets_at: number | null;
  cancelled: boolean;
  done: boolean;
}

/** What goes with a message besides pictures. */
export interface Added {
  kind: 'file' | 'findings';
  label: string;
  /** What the assistant gets. */
  text: string;
  /** The findings that it is made of. */
  findings?: Finding[];
}

/** A message to send later. */
export interface MessageDraft {
  text: string;
  images: string[];
  added?: Added[];
  selection?: KiCadSelection | null;
  /** The earlier message that this one takes the place of. */
  replaces?: string | null;
  /** What the chat shows for it, when a button wrote the text. */
  shown?: string;
  /** It has nothing to do with the chat, and gets one of its own. */
  apart?: boolean;
}

/** One that waits, see waiting_api.py. */
export interface WaitingMessage extends MessageDraft {
  id: string;
  session_id: string | null;
  /** When it is sent, in seconds since 1970.  Without a time it is sent after the running reply. */
  at: number | null;
  /** Why it could not be sent. */
  problem: string;
}

export interface KiCadDocument {
  file: string;
  kind: 'schematic' | 'board';
  sheet: string;
  unsaved_changes: boolean;
  project_dir: string;
  project_name: string;
}

export interface KiCadSelection {
  file: string;
  kind: 'schematic' | 'board';
  sheet: string;
  count: number;
  items: { kind: string; id: string; reference?: string; value?: string; name?: string }[];
  /** The selection in a few words, such as "C11". */
  label: string;
}

/** Something that may be wrong with the design. */
export interface Finding {
  id: string;
  rule: string;
  severity: 'error' | 'warning' | 'note';
  message: string;
  /** Facts from the design or a datasheet that show it. */
  evidence: string[];
  references: string[];
  nets: string[];
  /** What would solve it, as something to ask the assistant for. */
  fix: string;
  sheet: string;
  ids: string[];
  source: 'rules' | 'requirements' | 'ERC' | 'DRC' | 'review';
}

/** The last check of the design, or the one that runs. */
export interface DesignReview {
  /** The schematic that was checked; empty before the first check. */
  path: string;
  running: boolean;
  /** What it is doing. */
  stage: string;
  with_model: boolean;
  model: string;
  topics_done: number;
  topics: number;
  findings: Finding[];
  dismissed: (Finding & { reason: string })[];
  checked: string[];
  not_checked: string[];
  /** Remarks of the model that did not hold, with the reason. */
  dropped: string[];
  tokens: number;
  error: string;
  finished: boolean;
}

/** Parts and nets of the open project. */
export interface DesignNames extends ApiResult {
  parts: { reference: string; value: string; sheet: string; pins: number }[];
  nets: { name: string; pins: number }[];
}

/** A recipe that the assistant follows when the user picks it. */
export interface Skill {
  name: string;
  /** When to use it. */
  description: string;
  source: 'KiAssist' | 'user' | 'project';
}

/** The pages of the dock that can be asked for. */
export type DockView = 'chat' | 'parts' | 'board' | 'check';

/** The replies as the open chat shows them. */
export interface OpenRuns {
  run: RunState | null;
  /** The running reply of another chat. */
  elsewhere: RunState | null;
  /** The answer beside the reply, while it is written. */
  side: RunState | null;
}

/** What happens in KiAssist, for every window. */
export type BackendEvent =
  | { type: 'state'; project_path: string | null; session_id: string | null; edits_allowed: boolean; review: DesignReview; waiting: WaitingMessage[] } & OpenRuns
  | { type: 'waiting'; waiting: WaitingMessage[] }
  | { type: 'disconnected' }
  | { type: 'project'; path: string }
  | { type: 'providers' }
  | { type: 'session'; session_id: string | null } & OpenRuns
  | { type: 'chats' }
  | { type: 'edits_allowed'; session_id: string; allowed: boolean }
  | { type: 'draft'; draft_id: string }
  | { type: 'dock_view'; view: DockView }
  | { type: 'settings'; provider: string }
  | { type: 'kicad'; documents: KiCadDocument[]; selection: KiCadSelection | null; busy: boolean }
  | { type: 'run_started' | 'run_finished'; run: RunState }
  | { type: 'text' | 'thinking'; stream_id: string; text: string }
  | { type: 'activity'; stream_id: string; label: string | null; /** For how long it goes on already. */ ms: number }
  | { type: 'tool'; stream_id: string; index: number; step: StreamToolEntry }
  | { type: 'approval'; stream_id: string; approval: ApprovalRequest | null }
  | { type: 'question'; stream_id: string; question: RunQuestion | null }
  | { type: 'plan'; stream_id: string; plan: Plan | null }
  | { type: 'corrections'; stream_id: string; corrections: Correction[] }
  | { type: 'part'; stream_id: string; part: RunPart }
  | { type: 'review'; review: DesignReview }
  | { type: 'job'; stage: string }
  | { type: 'usage'; stream_id: string; usage: Record<string, number>; context_window: number }
  | { type: 'log'; stream_id: string; log_id: string | null };

/** A supply: what makes it and what hangs on it.  What is not `certain` is a guess. */
export interface PowerRail {
  net: string;
  volts: number | null;
  volts_from: string;
  volts_certain: boolean;
  feeds: { part: string; value: string; kind: string; from: string[]; from_certain: boolean; certain: boolean; why: string }[];
  loads: { part: string; pins: string[] }[];
  connectors: string[];
  capacitance_text: string;
  capacitors: string[];
}

export interface PinoutRow {
  pin: string;
  name: string;
  kind: string;
  net: string;
  /** What is at the other end, in a few words. */
  to: string;
}

export interface Offer {
  lcsc: string;
  mpn: string;
  manufacturer: string;
  description: string;
  package: string;
  stock: number;
  basic: boolean;
  url: string;
  checked: string;
}

export type PartOrder = 'common' | 'price';

/** A part in JLCPCB's catalogue. */
export interface FoundPart {
  mpn: string;
  manufacturer: string;
  lcsc: string;
  category: string;
  package: string;
  /** Its values by name, such as "Output Voltage". */
  specs: Record<string, string>;
  /** Only when there are no `specs`. */
  description?: string;
  stock: number;
  basic: boolean;
  min_quantity: number;
  /** In US dollars, for the quantity that was asked for. */
  unit_price: number | null;
  datasheet: string;
  url: string;
  /** The words of the search that its entry does not confirm. */
  not_said: string[];
}

export interface PartSearch {
  searched: string;
  quantity: number;
  in_design: {
    references: string[]; value: string; footprint: string; mpn: string; lcsc: string; description: string; not_said: string[];
  }[];
  in_libraries: { lib_id: string; value: string; description: string; footprint: string; not_said: string[] }[];
  found: FoundPart[];
  notes: string[];
}

/** What the design says about selected parts of one kind. */
export interface SelectedPart {
  references: string[];
  value: string;
  /** Such as "0603", if the footprint says so. */
  size: string;
  package: string;
  mpn: string;
  manufacturer: string;
  lcsc: string;
  /** What to search for, or nothing if the design does not say enough. */
  search: string;
}

/** A field on the symbol of a part. */
export interface PartField {
  name: string;
  value: string;
  /** False for one that the user's settings leave out. */
  used: boolean;
  about: string;
}

/** A part that is looked at.  It is not saved yet. */
export interface LoadedPart {
  id: string;
  name: string;
  /** How its references begin, such as "U". */
  prefix: string;
  mpn: string;
  manufacturer: string;
  package: string;
  description: string;
  datasheet: string;
  lcsc: string;
  value: string;
  /** Where it comes from: "EasyEDA", the name of a file, or its link in a library. */
  source: string;
  fields: PartField[];
  /** "resistor", "capacitor", "inductor" or "diode" when it is drawn with KiCad's symbol and footprint for these. */
  simple: string;
  has_symbol: boolean;
  has_footprint: boolean;
  has_model: boolean;
  /** One for each unit. */
  symbol_pictures: string[];
  footprint_picture: string;
  symbol_from: string;
  footprint_from: string;
  /** What to go back to when another drawing was chosen. */
  own_symbol: string;
  own_footprint: string;
  /** Names of the footprints that came with it, if there are several. */
  footprints: string[];
  /** The footprint in KiCad's libraries that is the same. */
  kicad_footprint: string;
  /** The footprint is one in a library, and is copied to the part only if `copy_footprint` says so. */
  footprint_linked: boolean;
  copy_footprint: boolean;
  pins: number;
  pads: number;
  /** What is wrong when the pins do not fit the pads. */
  mismatch: string;
  warnings: string[];
  /** KiCad's libraries have all of it, so it need not be saved; and whether that is usual for it. */
  can_keep: boolean;
  keep: boolean;
  /** Name of the library that it goes into by the settings, or nothing without a project. */
  library: string;
  already_there: boolean;
}

/** One of several parts from the user's files. */
export interface PartInBrief {
  id: string;
  name: string;
  source: string;
  /** Of "symbol", "footprint" and "3D model". */
  missing: PartDrawing[];
  description: string;
  manufacturer: string;
}

export type PartDrawing = 'symbol' | 'footprint' | '3D model';

/** How a part differs from the one in a library that has its name. */
export interface PartComparison {
  /** The one that is there, as `library:name`. */
  there: string;
  /** What the new one can add to it. */
  adds: string[];
  same_pins: boolean;
  rows: { what: string; yours: string; this: string; problem: boolean }[];
}

/** What to do with a part of the same name that is there. */
export type ExistingPart = 'use' | 'update' | 'replace' | 'both';

export interface PartTargets extends ApiResult {
  /** "project" or the id of a library. */
  usual: string;
  /** Name of the project's library for new parts, or nothing without a project. */
  project: string;
  libraries: { id: string; path: string }[];
}

export type SavedPart = ApiResult & { lib_id?: string; warnings?: string[]; comparison?: PartComparison };
export type OpenedPart = ApiResult & { part?: LoadedPart };

/** A resistor, capacitor or inductor that the words of a search describe. */
export interface SimplePart {
  kind: string;
  value: string;
  package: string;
  specs: Record<string, string>;
  /** Such as "10k, 1 %, 0603". */
  text: string;
  symbol: string;
  footprint: string;
}

/** What is on this computer for the words of a search. */
export interface OwnParts extends ApiResult {
  /** What was looked for: the words, or the part number that a link leads to. */
  words: string;
  number: { mpn: string; lcsc: string };
  in_design: PartSearch['in_design'];
  in_libraries: PartSearch['in_libraries'];
  in_kicad: { lib_id: string; description: string; footprint: string }[];
  notes: string[];
  simple: SimplePart[];
}

/** A site that has a symbol and footprint to download. */
export interface CadSite {
  site: string;
  url: string;
  has_symbol: boolean;
  has_footprint: boolean;
  has_model: boolean;
}

export interface PartModel extends ApiResult {
  /** STEP file in base64. */
  step?: string;
  footprint?: string;
  offset?: Point3;
  scale?: Point3;
  rotate?: Point3;
  /** False when the footprint is one in a library, which is not changed from here. */
  movable?: boolean;
}

export type Point3 = [number, number, number];

export interface FieldRule {
  name: string;
  used: boolean;
  /** What KiAssist calls it, or nothing for one of the user's own. */
  known: string;
  about: string;
}

/** Where new parts go, their fields, and the symbols of simple parts. */
export interface NewPartSettings extends ApiResult {
  goes: 'project' | 'library';
  project_library: string;
  libraries: { id: string; path: string }[];
  /** The user's library for symbols, footprints and 3D models; nothing where KiAssist decides. */
  symbols: string;
  footprints: string;
  models: string;
  footprint_libraries: string[];
  fields: FieldRule[];
  simple: Record<string, string>;
  usual_simple: Record<string, string>;
}

/** A file for KiCad's Remote Symbols panel. */
export interface PanelAsset {
  type: 'symbol' | 'footprint' | '3dmodel';
  name: string;
  compression: 'NONE';
  /** In base64. */
  content: string;
}

export type PlacedPart = SavedPart & { reference?: string; near?: string; draft_id?: string; where?: 'KiCad' | 'file' };

export interface BomLine {
  references: string[];
  quantity: number;
  needed: number;
  value: string;
  footprint: string;
  mpn: string;
  manufacturer: string;
  lcsc: string;
  status: '' | 'found' | 'open' | 'unclear' | 'not_found' | 'no_answer';
  note: string;
  offer?: Offer & { buy: number; unit_price: number | null; cost: number | null; enough_stock: boolean };
  suggestions?: Offer[];
  /** Parts of the design with the same value and footprint that have a part number. */
  twin?: PartChoice;
}

/** A part number, and the parts of the design that get it or have it. */
export interface PartChoice {
  references: string[];
  mpn: string;
  manufacturer: string;
  lcsc: string;
}

export interface Bom {
  boards: number;
  lines: BomLine[];
  not_placed: BomLine[];
  excluded: BomLine[];
  part_count: number;
  missing: string[];
  /** The same without the part numbers that are missing. */
  missing_besides_numbers: string[];
  cost?: {
    currency: string;
    total: number;
    per_board: number;
    complete: boolean;
    without_price: string[];
    not_basic: number;
    checked: string;
    note: string;
  };
}

/** A part as the board page names it. */
export interface BoardPart {
  reference: string;
  value: string;
  /** Without its library. */
  footprint: string;
}

/** What an update from the schematic would do to the board. */
export interface BoardDifference {
  new: BoardPart[];
  /** In the schematic, but without a footprint. */
  without_footprint: BoardPart[];
  /** On the board, but not in the schematic. */
  gone: BoardPart[];
  changed: (BoardPart & { what: string[] })[];
  same: number;
}

/** Footprints with the same pads as that of some parts. */
export interface OtherFootprints {
  references: string[];
  /** The one they have, as `library:name`. */
  footprint: string;
  found: { link: string; name: string; library: string }[];
}

/** What stands in the way of ordering a board. */
export interface OrderCheck {
  ready: boolean;
  summary: string;
  items: { id: string; status: 'blocker' | 'warning' | 'ok'; message: string; evidence: string[] }[];
  not_checked: string[];
  limits: { name: string; source: string; date: string };
}

export interface OrderPackage {
  folder: string;
  summary: string;
  files: { name: string; what: string; bytes: number }[];
  accepted: { id: string; message: string; reason: string }[];
  settings: string[];
  notes: string[];
  warnings: string[];
  not_checked: string[];
}

export interface DesignVersion {
  id: string;
  short: string;
  date: string;
  subject: string;
}

export interface Comparison {
  before: string;
  after: string;
  same: boolean;
  schematic: string[];
  board: string[];
  new_issues: string[];
  solved_issues: string[];
  notes: string[];
  pictures: { title: string; before: DraftPicture | null; after: DraftPicture | null }[];
}

/** What is missing before KiAssist works inside KiCad. */
export interface KiCadSetup extends ApiResult {
  kicad_version?: string;
  can_edit?: boolean;
  opened_once?: boolean;
  running?: boolean;
  api_on?: boolean;
  dock_added?: boolean;
  /** Whether the PCB Editor has KiAssist's button. */
  button_added?: boolean;
  panel_address?: string;
}

/** The program that routes boards, and what installing it means. */
export interface RouterStatus extends ApiResult {
  installed?: boolean;
  installing?: boolean;
  supported?: boolean;
  name?: string;
  version?: string;
  licence?: string;
  website?: string;
  folder?: string;
  /** Only while it is not installed. */
  download_mb?: number;
  disk_mb?: number;
}

export interface StartStreamResult extends ApiResult {
  stream_id?: string;
  session_id?: string;
  user_message_id?: string;
  /** "busy" when another stream is still running. */
  code?: string;
  log_id?: string | null;
}

export interface LLMLogEntry {
  id: string;
  timestamp: number;
  provider: string;
  model: string;
  system_prompt: string;
  messages: Array<{
    role: string;
    content: string;
    tool_calls?: Array<{ id: string; name: string; arguments: Record<string, unknown> }>;
    tool_results?: Array<{ tool_call_id: string; content: string; is_error: boolean }>;
  }>;
  tool_count: number;
  tool_names: string[];
  response_text: string;
  response_tool_calls: Array<{ id: string; name: string; arguments: Record<string, unknown> }>;
  usage: Record<string, number>;
  duration_ms: number;
  is_stream: boolean;
  error: string;
  done: boolean;
}

export interface LLMLogResult extends ApiResult {
  entries: LLMLogEntry[];
}

export interface ProjectValidationResult extends ApiResult {
  valid?: boolean;
  project_path?: string;
  project_dir?: string;
  project_name?: string;
  pcb_path?: string;
  schematic_path?: string;
}

export interface BrowseProjectResult extends ProjectValidationResult {
  path?: string;
}

export interface ProjectsListResult extends ApiResult {
  open_projects: KiCadInstance[];
  recent_projects: RecentProject[];
}

// Requirements Wizard types
export interface WizardQuestion {
  id: string;
  category: string;
  question: string;
  placeholder?: string;
  multiline?: boolean;
}

export interface WizardQuestionsResult extends ApiResult {
  questions?: WizardQuestion[];
}

export interface RequirementsFileResult extends ApiResult {
  requirements_exists?: boolean;
  requirements_path?: string;
  todo_exists?: boolean;
  todo_path?: string;
}

export interface RequirementsContentResult extends ApiResult {
  content?: string;
}

export interface SaveRequirementsResult extends ApiResult {
  saved_files?: string[];
}

export interface SynthesizeResult extends ApiResult {
  requirements?: string;
  todo?: string;
}

// Context Lifecycle types
export interface ContextLifecycleQA {
  question: string;
  answer: string;
}

export interface ContextLifecycleState extends ApiResult {
  state?: 'idle' | 'extracting' | 'questioning' | 'refining' | 'generating' | 'done';
  raw_context?: string;
  questions?: { question: string; suggestions: string[] }[];
  current_question_index?: number;
  answers?: ContextLifecycleQA[];
  requirements?: string;
  synthesized_context?: string;
  error?: string;
}

// Multi-provider AI types
export interface ProviderModel {
  id: string;
  name: string;
  /** gemma4 only: whether the GGUF is on disk. */
  downloaded?: boolean;
}

/** A program that answers with the user's own sign-in: Claude Code or Codex. */
export interface AgentInfo {
  program: string;
  installed: boolean;
  /** It is being looked at; what is known comes with the event `providers`. */
  checking: boolean;
  version: string;
  /** Who pays, such as "Claude Max subscription". */
  account: string;
  /** An API key is used, so each request costs extra. */
  billed_by_use: boolean;
  install_url: string;
  /** The command that signs in. */
  sign_in: string;
}

export interface ProviderInfo {
  id: string;
  name: string;
  models: ProviderModel[];
  default_model: string;
  key_url: string;
  key_prefix: string;
  key_min_length: number;
  has_key: boolean;
  /** Single-source-of-truth readiness flag (key configured AND server reachable / model downloaded). */
  ready?: boolean;
  /** Human-readable reason when not ready. */
  not_ready_reason?: string;
  /** claude-code and codex only. */
  agent?: AgentInfo;
  /** How hard the model works, and the levels to choose from. */
  effort?: string;
  effort_levels?: string[];
  /** Base URL for local model providers (id === 'local') */
  base_url?: string;
  /** Server status for Gemma 4 provider (id === 'gemma4') */
  server_status?: GemmaServerStatus;
  /** gemma4 only: whether the llama.cpp engine is installed. */
  engine_installed?: boolean;
}

export interface ModelSelection {
  provider: string;
  model: string;
}

export interface ModelConfig {
  primary: ModelSelection;
  secondary: ModelSelection;
}

export interface ModelConfigResult extends ApiResult, ModelConfig {}

export interface ProvidersResult extends ApiResult {
  providers?: ProviderInfo[];
  current_provider?: string;
  current_model?: string;
  secondary_provider?: string;
  secondary_model?: string;
}

export interface LocalModelsResult extends ApiResult {
  models: ProviderModel[];
  base_url?: string;
}

// Gemma 4 local model types
export interface GemmaModelInfo {
  id: string;
  name: string;
  filename: string;
  size_label: string;
  size_bytes: number;
  description: string;
  context_window: number;
  release_tag: string;
  downloaded: boolean;
  path: string;
}

export interface GemmaServerStatus {
  running: boolean;
  /** stopped | starting | running */
  state?: 'stopped' | 'starting' | 'running';
  url: string | null;
  model_id: string | null;
  starting_model_id?: string | null;
  port: number;
  /** Effective context size of the running server (tokens). */
  n_ctx?: number | null;
  /** Server was started by an earlier KiAssist session and adopted. */
  adopted?: boolean;
  /** Why the most recent start failed. */
  last_error?: string | null;
  /** A foreign process occupying the default port. */
  stray?: { pid: number | null; name: string | null } | null;
}

export interface LlamaInstallProgress {
  status: 'idle' | 'downloading' | 'extracting' | 'completed' | 'error' | 'cancelled';
  backend: string;
  build: string;
  asset: string;
  asset_index: number;
  asset_count: number;
  downloaded_bytes: number;
  total_bytes: number;
  speed_bytes_per_sec: number;
  percent: number;
  error: string;
}

export interface LlamaEngineStatus extends ApiResult {
  installed: boolean;
  active: { binary: string; source: 'env' | 'installed' | 'path'; build?: string; backend?: string } | null;
  pinned_build: string;
  preferred_backend: string;
  recommended_backend: string;
  planned_assets: string[];
  plan_error: string;
  update_available: boolean;
  gpu: { nvidia: boolean; nvidia_name: string; cuda_driver_version: string | null; vulkan: boolean };
  platform: string;
  install: LlamaInstallProgress;
}

export interface LocalModelSettings extends ApiResult {
  backend: string;
  /** null = default (32K), 0 = let llama.cpp fit it to memory. */
  n_ctx: number | null;
  tools_enabled: boolean;
}

export interface GemmaModelsResult extends ApiResult {
  models: GemmaModelInfo[];
  server_status: GemmaServerStatus;
}

export interface GemmaDownloadProgress {
  model_id: string;
  filename: string;
  total_bytes: number;
  downloaded_bytes: number;
  speed_bytes_per_sec: number;
  eta_seconds: number;
  status: 'idle' | 'downloading' | 'completed' | 'error' | 'cancelled';
  error: string;
  percent: number;
}

export interface GemmaServerResult extends ApiResult {
  url?: string;
  model_id?: string;
  /** Returned by the non-blocking start: poll get_gemma_server_status. */
  starting?: boolean;
  code?: string;
}

// Session management types
export interface SessionInfo {
  session_id: string;
  started_at: string;
  last_at: string;
  message_count: number;
  /** How many of them the user wrote. */
  question_count: number;
  /** The name of the chat, or else its first message, cut off.  Missing if that has no text. */
  title?: string;
  named: boolean;
  /** How the last reply ended, if that was not its end. */
  ended: '' | 'failed' | 'stopped';
  /** After a search, the text around what was found; empty if that is the title. */
  found?: string;
}

export interface SessionsResult extends ApiResult {
  sessions: SessionInfo[];
  current_session_id?: string | null;
}

/** Display metadata persisted with an assistant turn. */
export interface SessionMessageMeta {
  /** The question that this answers, if it was asked beside a running reply. */
  beside?: string;
  provider?: string;
  model?: string;
  log_id?: string | null;
  usage?: Record<string, number>;
  thinking?: string;
  tool_history?: StreamToolEntry[];
  /** Text and tool calls in order.  Missing in chats of earlier versions. */
  parts?: RunPart[];
  /** What was selected in KiCad. */
  selection?: string;
  /** Files and findings that were sent with it. */
  added?: Added[];
  /** The plan as it was after this reply. */
  plan?: Plan;
  display_text?: string;
  /** What the assistant got, when a button wrote the message and `display_text` is shown for it. */
  asked?: string;
  cancelled?: boolean;
  /** Missing in chats of earlier versions. */
  worked_ms?: number;
  error?: string;
  /** When the limit that stopped the reply is over, in seconds since 1970. */
  resets_at?: number;
  /** UI-created note (context Q&A, notices). */
  note?: boolean;
  error_card?: { title: string; body: string; openSettingsFor?: string; retryable?: boolean };
  retry_text?: string;
}

export interface SessionMessage {
  /** History entry id (used to rewind for regenerate / edit). */
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: string | null;
  meta: SessionMessageMeta;
  ui_only: boolean;
  /** Pictures sent with the message, as `data:` URLs. */
  images: string[];
}

export interface ResumeSessionResult extends ApiResult {
  session_id?: string | null;
  messages?: SessionMessage[];
  project_path?: string | null;
  edits_allowed?: boolean;
}

export interface ExportSessionResult extends ApiResult {
  content?: string;
}

// Web component search types
export interface WebSearchResult {
  title: string;
  url: string;
  snippet?: string;
}

export interface ComponentSearchResult extends ApiResult {
  response?: string;
  search_results?: WebSearchResult[];
  query?: string;
  /** Who searched: the id of the AI provider, or 'duckduckgo' for a model without a search of its own. */
  grounding?: string;
}

/** A library in KiCad's list that does not come with KiCad. */
export interface OwnLibrary {
  id: string;
  group: 'yours' | 'project';
  /** Where its symbols and footprints are. */
  symbols: string;
  footprints: string;
  /** Why KiCad, or KiAssist, cannot read some of it. */
  problem: string;
  readable: boolean;
}

export interface LibraryProblem {
  key: string;
  kind: 'symbol' | 'footprint' | 'file';
  part: string;
  message: string;
  why: string;
  repair: boolean;
}

/** What goes wrong in KiCad with the parts of a library. */
export interface LibraryHealth {
  id: string;
  symbols: number;
  footprints: number;
  models: number;
  problems: LibraryProblem[];
  /** What does not change how the parts work. */
  small: { what: string; parts: string[] }[];
  /** The parts whose small things a repair takes care of. */
  small_repairs: string[];
  no_datasheet: string[];
  parts: { name: string; description: string }[];
  from_kicad: boolean;
  /** When the repair was that can be taken back, if there is one. */
  undo: string;
}

export interface LibraryRepair {
  id: string;
  library: string;
  notes: string[];
  /** The lines that change, with `-`, `+` or a space before each. */
  changes: { key: string; part: string; lines: string[]; more: number }[];
}

export interface BackendApi {
  echo_message: (message: string) => Promise<string>;
  detect_kicad_instances: () => Promise<KiCadInstance[]>;
  // API key management (provider-aware)
  check_api_key: (provider?: string) => Promise<boolean>;
  set_api_key: (apiKey: string, provider?: string) => Promise<ApiResult>;
  // Provider management
  get_providers: () => Promise<ProvidersResult>;
  set_provider: (provider: string, model: string) => Promise<ApiResult>;
  get_step_limit: () => Promise<ApiResult & { steps: number; default: number }>;
  set_step_limit: (steps: number | null) => Promise<ApiResult>;
  /** If the system tells the user when the assistant needs them. */
  get_call_back: () => Promise<ApiResult & { on: boolean }>;
  set_call_back: (on: boolean) => Promise<ApiResult>;
  set_effort: (provider: string, effort: string | null) => Promise<ApiResult & { effort?: string }>;
  // Dual-model (primary / secondary) configuration
  get_model_config: () => Promise<ModelConfigResult>;
  set_secondary_model: (provider: string, model: string) => Promise<ApiResult>;
  // Local model management
  get_local_models: () => Promise<LocalModelsResult>;
  set_local_base_url: (baseUrl: string) => Promise<ApiResult>;
  // Gemma 4 local model management
  get_gemma_models: () => Promise<GemmaModelsResult>;
  download_gemma_model: (modelId: string) => Promise<ApiResult>;
  cancel_gemma_download: () => Promise<ApiResult>;
  get_gemma_download_progress: () => Promise<GemmaDownloadProgress>;
  delete_gemma_model: (modelId: string) => Promise<ApiResult>;
  start_gemma_server: (modelId: string, nCtx?: number | null, nGpuLayers?: number | null, wait?: boolean) => Promise<GemmaServerResult>;
  stop_gemma_server: () => Promise<ApiResult>;
  get_gemma_server_status: () => Promise<GemmaServerStatus>;
  stop_stray_server: () => Promise<ApiResult & { pid?: number }>;
  // llama.cpp engine
  get_llama_engine_status: () => Promise<LlamaEngineStatus>;
  install_llama_engine: (backend?: string | null) => Promise<ApiResult & { backend?: string; assets?: string[] }>;
  get_llama_engine_install_progress: () => Promise<LlamaInstallProgress>;
  cancel_llama_engine_install: () => Promise<ApiResult>;
  get_local_model_settings: () => Promise<LocalModelSettings>;
  set_local_model_settings: (backend?: string | null, nCtx?: number | null, toolsEnabled?: boolean | null) => Promise<LocalModelSettings>;
  // Chat API
  send_message: (message: string, model?: string) => Promise<SendMessageResult>;
  // Streaming API
  start_stream_message: (message: string, model?: string | null, raw_mode?: boolean, replaceFromId?: string | null, selection?: KiCadSelection | null, images?: string[], shown?: string, added?: Added[]) => Promise<StartStreamResult>;
  /** Add to the running reply; `code` is "finished" when there is none any more. */
  correct_stream: (message: string, selection?: KiCadSelection | null, images?: string[], added?: Added[]) => Promise<ApiResult & { correction_id?: string; code?: string }>;
  withdraw_correction: (correctionId: string) => Promise<ApiResult>;
  answer_question: (streamId: string, questionId: string, answer: RunAnswer) => Promise<ApiResult>;
  steer_stream: (message: string, model?: string | null, selection?: KiCadSelection | null, added?: Added[]) => Promise<StartStreamResult>;
  /** Keep a file that goes with a message.  *data* is a `data:` URL. */
  add_file: (name: string, data: string) => Promise<ApiResult & { added?: Added }>;
  get_skills: () => Promise<ApiResult & { skills?: Skill[] }>;
  cancel_stream: (streamId?: string | null) => Promise<ApiResult>;
  /** Send it at a time, after the running reply, or now if there is none.  Without success it waits and says why. */
  send_later: (draft: MessageDraft, at?: number | null) => Promise<ApiResult>;
  send_waiting: (waitingId: string) => Promise<ApiResult & { code?: 'busy' }>;
  drop_waiting: (waitingId: string) => Promise<ApiResult>;
  get_kicad_setup: () => Promise<KiCadSetup>;
  set_up_kicad: () => Promise<KiCadSetup>;
  get_router: () => Promise<RouterStatus>;
  install_router: () => Promise<RouterStatus>;
  remove_router: () => Promise<RouterStatus>;
  change_board_button: (wanted: boolean) => Promise<KiCadSetup>;
  open_dock: (view?: DockView) => Promise<ApiResult>;
  /** With *settings*, a provider or an empty text, the window shows the settings of the assistant. */
  open_main_window: (settings?: string) => Promise<ApiResult>;
  get_draft: (draftId: string) => Promise<ApiResult & { draft?: DraftSummary }>;
  get_draft_before: (draftId: string) => Promise<ApiResult & { pictures?: DraftPicture[] }>;
  skip_changes: (streamId: string, approvalId: string, draftId: string, skip: number[]) => Promise<ApiResult>;
  open_review: () => Promise<ApiResult>;
  get_datasheet_page: (id: string, page: number, question: string) => Promise<ApiResult & Partial<SheetPage>>;
  get_simulation: (id: string) => Promise<ApiResult & { simulation?: Simulation }>;
  close_review: () => Promise<ApiResult>;
  undo_draft: (draftId: string) => Promise<ApiResult>;
  respond_to_approval: (streamId: string, approvalId: string, decision: ApprovalDecision, reason?: string, comments?: PictureComment[]) => Promise<ApiResult>;
  // Checking the design
  start_review: (withModel?: boolean) => Promise<ApiResult>;
  cancel_review: () => Promise<ApiResult>;
  get_review: () => Promise<ApiResult & { review: DesignReview; outdated: boolean }>;
  dismiss_finding: (findingId: string, reason?: string) => Promise<ApiResult>;
  restore_finding: (findingId: string) => Promise<ApiResult>;
  show_in_kicad: (references?: string[], nets?: string[], ids?: string[], board?: boolean | null) => Promise<ApiResult>;
  cancel_design_job: () => Promise<ApiResult>;
  get_power_tree: () => Promise<ApiResult & { tree?: { rails: PowerRail[]; without_source: string[] }; parts?: { reference: string; value: string }[] }>;
  get_pinout: (reference: string) => Promise<ApiResult & { pins?: PinoutRow[] }>;
  compare_board: () => Promise<ApiResult & { has_board: boolean; difference?: BoardDifference }>;
  draft_board_update: (deleteExtra?: boolean) => Promise<ApiResult & { draft?: DraftSummary }>;
  /** Put a draft into the design that the user has seen. */
  place_draft: (draftId: string) => Promise<ApiResult & { draft_id?: string; where?: string }>;
  find_other_footprints: (references: string[], words?: string) => Promise<ApiResult & Partial<OtherFootprints>>;
  draw_library_footprint: (link: string) => Promise<ApiResult & { picture?: string }>;
  draft_other_footprint: (references: string[], link: string) => Promise<ApiResult & { draft?: DraftSummary; schematic_draft?: string }>;
  place_other_footprint: (schematicDraft: string) => Promise<ApiResult & { draft_id?: string; where?: string }>;
  get_requirements: () => Promise<ApiResult & { requirements: { id: string; text: string }[] }>;
  remove_requirement: (id: string) => Promise<ApiResult>;
  find_parts: (
    words: string, maxPrice: number | null, quantity: number, order: PartOrder,
  ) => Promise<ApiResult & { cancelled?: boolean; parts?: PartSearch }>;
  describe_parts: (references: string[]) => Promise<ApiResult & { part?: SelectedPart | null }>;
  find_own_parts: (words: string) => Promise<OwnParts>;
  find_cad_files: (mpn: string, manufacturer: string) => Promise<ApiResult & { sites?: CadSite[] }>;
  find_drawings: (kind: 'symbol' | 'footprint', words: string, library?: string) => Promise<ApiResult & { found?: { link: string; description: string }[] }>;
  load_part: (mpn: string, lcsc: string) => Promise<OpenedPart>;
  load_simple_part: (kind: string, value: string, packageName: string, specs: Record<string, string>) => Promise<OpenedPart>;
  load_library_part: (libId: string) => Promise<OpenedPart>;
  open_drawn_part: (name: string) => Promise<OpenedPart>;
  get_loaded_part: (partId: string) => Promise<OpenedPart>;
  /** Each file is a part of its own, unless it has what the part `into` lacks. */
  load_files: (files: { name: string; content: string }[], into: string) => Promise<OpenedPart & { parts?: PartInBrief[]; problems?: string[] }>;
  change_part: (
    partId: string, name: string | null, fields?: Record<string, string | null>, used?: Record<string, boolean>,
  ) => Promise<OpenedPart>;
  choose_symbol: (partId: string, link: string) => Promise<OpenedPart>;
  choose_footprint: (partId: string, link: string) => Promise<OpenedPart>;
  copy_footprint: (partId: string, copy: boolean) => Promise<OpenedPart>;
  take_from_part: (partId: string, otherId: string, what: PartDrawing[]) => Promise<OpenedPart>;
  get_part_model: (partId: string) => Promise<PartModel>;
  place_part_model: (partId: string, offset: Point3, rotate: Point3) => Promise<OpenedPart>;
  get_part_targets: () => Promise<PartTargets>;
  new_part_library: (name: string) => Promise<ApiResult & { target?: string }>;
  look_at_target: (partId: string, target: string) => Promise<ApiResult & {
    library?: string; already_there?: boolean; comparison?: PartComparison | null;
  }>;
  get_new_part_settings: () => Promise<NewPartSettings>;
  set_new_part_settings: (
    changes: Partial<Pick<NewPartSettings, 'goes' | 'symbols' | 'footprints' | 'models' | 'simple'>> & { fields?: Omit<FieldRule, 'about'>[] },
  ) => Promise<NewPartSettings>;
  /** `known` are the symbols of this kind that are in the schematic already, if KiCad can be asked. */
  get_panel_part: (partId: string, useExisting: boolean) => Promise<ApiResult & { assets?: PanelAsset[]; lib_id?: string; known?: string[] | null }>;
  panel_saved_part: (partId: string) => Promise<ApiResult>;
  look_for_placed: (libId: string, known: string[]) => Promise<ApiResult & { reference: string | null; busy: boolean }>;
  save_loaded_part: (partId: string, target: string, existing: ExistingPart | '', allowPinMismatch: boolean) => Promise<SavedPart>;
  place_loaded_part: (partId: string, near: string, target: string, existing: ExistingPart | '', allowPinMismatch: boolean) => Promise<PlacedPart>;
  place_library_symbol: (libId: string, near: string) => Promise<PlacedPart>;
  place_missing_units: (reference: string) => Promise<PlacedPart>;
  use_part_for: (references: string[], mpn: string, manufacturer: string, lcsc: string, datasheet: string) => Promise<PlacedPart>;
  /** Several part numbers as one change. */
  use_parts: (choices: PartChoice[]) => Promise<PlacedPart>;
  look_at_placed: (reference: string) => Promise<ApiResult & { pins?: number; open_pins?: string[]; missing_units?: number[]; has_board?: boolean }>;
  get_bom: (boards: number, prices: boolean) => Promise<ApiResult & { bom?: Bom }>;
  save_bom: (boards: number, style: 'general' | 'jlcpcb') => Promise<ApiResult & { path?: string }>;
  check_order: () => Promise<ApiResult & { check?: OrderCheck }>;
  make_order_files: (
    accepted: Record<string, string>, jlcpcb: boolean, drawing: boolean, step: boolean,
  ) => Promise<ApiResult & { package?: OrderPackage; check?: OrderCheck }>;
  open_order_folder: (folder: string) => Promise<ApiResult>;
  list_design_versions: () => Promise<ApiResult & { versions?: DesignVersion[] }>;
  compare_design: (against: string, checks: boolean) => Promise<ApiResult & { comparison?: Comparison }>;
  get_design_names: () => Promise<DesignNames>;
  set_edits_allowed: (allowed: boolean) => Promise<ApiResult & { edits_allowed?: boolean }>;
  // LLM interaction log
  get_llm_log: (sinceId?: string | null) => Promise<LLMLogResult>;
  clear_llm_log: () => Promise<ApiResult>;
  // Context inspection (debug)
  get_last_llm_context: () => Promise<ApiResult & {
    system_prompt: string;
    tool_names: string[];
    project_path: string;
  }>;
  dry_run_message: (message: string, model?: string) => Promise<ApiResult & {
    system_prompt: string;
    messages: Array<{ role: string; content: string }>;
    tool_names: string[];
    provider: string;
    model: string;
  }>;
  // Provider model discovery
  fetch_provider_models: (provider: string) => Promise<ApiResult & {
    models?: ProviderModel[];
  }>;
  // Session reset
  new_chat_session: () => Promise<ApiResult>;
  // Project API
  get_recent_projects: () => Promise<RecentProject[]>;
  add_recent_project: (projectPath: string) => Promise<ApiResult>;
  remove_recent_project: (projectPath: string) => Promise<ApiResult>;
  validate_project_path: (path: string) => Promise<ProjectValidationResult>;
  browse_for_project: () => Promise<BrowseProjectResult>;
  get_projects_list: () => Promise<ProjectsListResult>;
  /** While a reply runs the project stays, unless the reply may be stopped. */
  set_project_path: (path: string, stop?: boolean) => Promise<ApiResult & { changed?: boolean; code?: 'busy' }>;
  // Session management
  get_sessions: (projectPath?: string | null, words?: string) => Promise<SessionsResult>;
  rename_chat: (sessionId: string, title: string) => Promise<ApiResult>;
  delete_chat: (sessionId: string) => Promise<ApiResult & { code?: 'busy' }>;
  ask_side: (message: string, selection?: KiCadSelection | null, images?: string[], added?: Added[]) => Promise<ApiResult & { stream_id?: string; code?: 'finished' | 'busy' }>;
  stop_side: () => Promise<ApiResult>;
  resume_session: (sessionId: string, projectPath?: string) => Promise<ResumeSessionResult>;
  get_active_session: () => Promise<ResumeSessionResult>;
  rewind_session: (messageId: string) => Promise<ApiResult & { removed?: number }>;
  export_session: (sessionId: string, projectPath?: string) => Promise<ExportSessionResult>;
  save_session_export: (sessionId: string) => Promise<ApiResult & { path?: string }>;
  // Requirements Wizard API
  get_wizard_questions: () => Promise<WizardQuestionsResult>;
  check_requirements_file: (projectDir: string) => Promise<RequirementsFileResult>;
  get_requirements_content: (projectDir: string) => Promise<RequirementsContentResult>;
  save_requirements: (projectDir: string, requirementsContent: string, todoContent?: string) => Promise<SaveRequirementsResult>;
  refine_wizard_questions: (initialAnswers: Record<string, string>, model?: string) => Promise<WizardQuestionsResult>;
  synthesize_requirements: (questions: WizardQuestion[], answers: Record<string, string>, projectName?: string, model?: string) => Promise<SynthesizeResult>;
  // Context Lifecycle API
  start_context_lifecycle: () => Promise<ContextLifecycleState>;
  get_context_lifecycle_state: () => Promise<ContextLifecycleState>;
  submit_context_answer: (answer: string) => Promise<ContextLifecycleState>;
  cancel_context_lifecycle: () => Promise<ContextLifecycleState>;
  // Web component search
  web_search_components: (query: string, model?: string) => Promise<ComponentSearchResult>;
  // Libraries
  list_libraries: () => Promise<ApiResult & { libraries: OwnLibrary[]; from_kicad: string[] }>;
  check_library: (name: string) => Promise<ApiResult & { health?: LibraryHealth }>;
  /** Works it out without changing anything; for all parts when none are named. */
  show_library_repair: (name: string, parts: string[]) => Promise<ApiResult & { repair?: LibraryRepair }>;
  make_library_repair: (repairId: string) => Promise<ApiResult & { copy?: string }>;
  undo_library_repair: (name: string) => Promise<ApiResult>;
  // Project context
  get_raw_project_context: () => Promise<ApiResult & { context?: string }>;
  get_synthesized_project_context: () => Promise<ApiResult & { context?: string }>;
  get_cached_project_context: () => Promise<ApiResult & { raw?: string; synthesized?: string }>;
  // Allow calling backend methods not yet fully typed above
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  [method: string]: (...args: any[]) => Promise<any>;
}
