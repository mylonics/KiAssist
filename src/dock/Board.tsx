/** What the board has to get from the schematic, and other footprints for the parts that are selected on it. */
import { useState, type FormEvent } from 'react';
import { count, listed } from '../shared/partWork';
import type { BoardDifference, BoardPart, OtherFootprints } from '../types/backend';
import { useBoard } from './boardStore';
import { DraftBody } from './Changes';
import { useParts } from './partsStore';
import { hindrance, useDescribed } from './selected';
import { useDock } from './store';

const nameOf = (link: string) => link.slice(link.indexOf(':') + 1);

/** What has to be done, in one sentence. */
function headline({ new: missing, without_footprint, changed, gone }: BoardDifference): string {
  const names = (parts: BoardPart[]) => listed(parts.map(part => part.reference));
  const verb = (parts: BoardPart[]) => (parts.length > 1 ? 'are' : 'is');
  if (missing.length) return `${names(missing)} ${verb(missing)} in the schematic but not on the board.`;
  if (changed.length) return `${names(changed)} ${verb(changed)} not like in the schematic.`;
  if (gone.length) return `${names(gone)} ${verb(gone)} on the board but not in the schematic.`;
  if (without_footprint.length) return `${names(without_footprint)} cannot be on the board without a footprint.`;
  return 'The board has the parts and nets of the schematic.';
}

function Row({ part, state, onBoard, children }: { part: BoardPart; state: string; onBoard: boolean; children?: string }) {
  const dock = useDock();
  return (
    <li>
      <button type="button" title="Show it in KiCad" onClick={() => dock.showInKiCad([part.reference], [], [], onBoard)}>
        <span className="split"><span><b>{part.reference}</b> {part.value}</span><span className="quiet">{state}</span></span>
        <span className="quiet">{children ?? part.footprint}</span>
      </button>
    </li>
  );
}

function Difference({ difference }: { difference: BoardDifference }) {
  return (
    <>
      <p><b>{headline(difference)}</b></p>
      <ul className="offers">
        {difference.new.map(part => <Row key={part.reference} part={part} state="missing" onBoard={false} />)}
        {difference.without_footprint.map(part => (
          <Row key={part.reference} part={part} state="no footprint" onBoard={false}>Choose one in the schematic first</Row>
        ))}
        {difference.changed.map(part => <Row key={part.reference} part={part} state="different" onBoard>{part.what.join(', ')}</Row>)}
        {difference.gone.map(part => <Row key={part.reference} part={part} state="not in the schematic" onBoard />)}
      </ul>
      {difference.same > 0 && <p className="quiet">{count(difference.same, 'part')} {difference.same > 1 ? 'are' : 'is'} the same in both.</p>}
    </>
  );
}

/** What is selected, and the way to other footprints for it. */
function Selected() {
  const board = useBoard();
  const dock = useDock();
  const references = useDescribed();
  const { selected } = useParts();
  if (!references.length) return <p className="quiet">Select a part on the board to give it another footprint.</p>;
  return (
    <section>
      <h3>Selected: {listed(references)}</h3>
      <div className="split">
        <span>{selected?.package}</span>
        <button type="button" disabled={board.busy || Boolean(hindrance(dock))} onClick={() => board.findOthers(references)}>Other footprint</button>
      </div>
      <p className="quiet">The change goes into the schematic as well, so the next update keeps it.</p>
    </section>
  );
}

function Others({ others }: { others: OtherFootprints }) {
  const board = useBoard();
  const [words, setWords] = useState('');
  const { chosen, pictures } = board;
  const library = others.footprint.slice(0, others.footprint.indexOf(':'));
  const search = (event: FormEvent) => {
    event.preventDefault();
    void board.findOthers(others.references, words);
  };
  const picture = (link: string, label: string) => (
    <figure>
      {pictures[link] ? <img className="copper" src={pictures[link]} alt={`Footprint ${nameOf(link)}`} /> : <div className="copper" />}
      <figcaption><b>{label}</b><br />{nameOf(link)}</figcaption>
    </figure>
  );
  return (
    <>
      <h3>Another footprint for {listed(others.references)}</h3>
      <div className="compared">
        {picture(others.footprint, 'Now')}
        {chosen && picture(chosen, 'Then')}
      </div>
      <form className="row" onSubmit={search}>
        <input
          className="field" type="search" value={words} aria-label="Footprint to find" autoComplete="off" spellCheck={false}
          placeholder="Search all libraries, such as 0603" onChange={event => setWords(event.target.value)}
        />
        <button type="submit">Find</button>
      </form>
      {others.found.length === 0 && <p>No other footprint has the same pads.</p>}
      <ul className="offers">
        {others.found.map(one => (
          <li key={one.link}>
            <button type="button" aria-pressed={one.link === chosen} onClick={() => board.choose(one.link)}>
              <span>{one.name}</span>
              {one.library !== library && <span className="quiet">{one.library}</span>}
            </button>
          </li>
        ))}
      </ul>
      <p className="quiet">These have the same pads. Whether the part fits is in its datasheet.</p>
    </>
  );
}

export function Board() {
  const dock = useDock();
  const board = useBoard();
  const { draft, others, difference, placed } = board;
  if (!board.hasBoard) {
    return <div className="parts"><p>This project has no board yet. Open its .kicad_pcb file in KiCad once.</p></div>;
  }
  if (draft) {
    return (
      <div className="parts">
        <section className="card approval" aria-label="Proposed change">
          <h3>Proposed change</h3>
          <p className="quiet">Not on your board yet</p>
          <DraftBody draft={draft} />
        </section>
      </div>
    );
  }
  if (others) return <div className="parts"><Others key={others.references.join()} others={others} /></div>;
  return (
    <div className="parts">
      {placed && (
        <div className="here">
          <p><b>The board is updated.</b> {placed.changes.join('. ')}.</p>
          <p className="quiet">
            {placed.inKiCad ? 'It is not saved yet. Edit > Undo in the PCB Editor takes it back.' : 'It is saved in the board’s file.'}
            {placed.hasNewParts && ' New parts are at the corner of the page and have to be placed and connected.'}
          </p>
        </div>
      )}
      {!difference && <p className="quiet">{board.reading ? 'Comparing the board with the schematic…' : 'The board was not compared with the schematic yet.'}</p>}
      {difference && <Difference difference={difference} />}
      {!board.reading && <p><button type="button" className="link" disabled={board.busy} onClick={() => board.read()}>Look again</button></p>}
      {dock.project && <Selected />}
    </div>
  );
}

/** What can be done with the board, at the bottom of the dock. */
export function BoardActions() {
  const dock = useDock();
  const board = useBoard();
  const [removeToo, setRemoveToo] = useState(false);
  const { busy, stage, problem, draft, others, chosen, difference } = board;
  const reason = hindrance(dock);
  const kinds = new Set(dock.documents.map(document => document.kind));
  const needsSchematic = kinds.has('board') && !kinds.has('schematic');
  const possible = difference ? board.count - difference.without_footprint.length : 0;
  if (!busy && !problem && !draft && !others && !possible) return null;
  return (
    <div className="do">
      {problem && !busy && <p className="problem" role="alert">{problem}</p>}
      {!busy && reason && <p className="quiet">{reason}</p>}
      {!busy && !reason && needsSchematic && <p className="quiet">Open the schematic in KiCad as well. KiCad updates an open board only from an open schematic.</p>}
      {busy ? (
        <div className="row">
          <span className="grow" role="status">{stage || 'Working'}…</span>
          <button type="button" onClick={() => board.stop()}>Stop</button>
        </div>
      ) : draft ? (
        <div className="actions">
          <button type="button" className="primary" disabled={Boolean(reason) || needsSchematic} onClick={() => board.place()}>Place in KiCad</button>
          <button type="button" onClick={() => board.discard()}>Discard</button>
        </div>
      ) : others ? (
        <div className="actions">
          <button type="button" className="primary" disabled={!chosen || Boolean(reason)} onClick={() => board.draftOther()}>Try it on the board</button>
          <button type="button" onClick={() => board.closeOthers()}>Cancel</button>
        </div>
      ) : possible > 0 && (
        <>
          {difference!.gone.length > 0 && (
            <label className="option">
              <input type="checkbox" checked={removeToo} onChange={event => setRemoveToo(event.target.checked)} />
              Remove what is not in the schematic
            </label>
          )}
          <div className="actions">
            <button
              type="button" className="primary" onClick={() => board.draftUpdate(removeToo)}
              disabled={Boolean(reason) || (!removeToo && possible === difference!.gone.length)}
            >Draft the board update</button>
          </div>
        </>
      )}
    </div>
  );
}
