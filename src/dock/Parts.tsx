/** Finding a part and putting it into the schematic, starting from what is selected there. */
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { inKiCad } from '../shared/kicadPanel';
import type { FoundPart, LoadedPart, PartSearch, SelectedPart } from '../types/backend';
import { isPartNumber, useParts, type Outcome } from './partsStore';
import { useDock } from './store';

const money = (amount: number) => amount.toLocaleString(undefined, {
  style: 'currency', currency: 'USD', maximumFractionDigits: amount < 0.1 ? 4 : 2,
});

/** "R1, R2 and R3" */
const listed = (names: string[]) => (names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`);

const count = (number: number, what: string) => `${number} ${what}${number === 1 ? '' : 's'}`;

const prefixOf = (reference: string) => reference.replace(/\d.*$/, '');

/** The references of the parts that are selected in KiCad. */
function useSelected(): string[] {
  const { selection } = useDock();
  const found = (selection?.items ?? []).filter(item => item.kind === 'symbol' || item.kind === 'footprint');
  return [...new Set(found.map(item => item.reference ?? ''))].filter(reference => reference && !reference.startsWith('#'));
}

/** What KiCad has selected, and a search for it. */
function Selected({ references }: { references: string[] }) {
  const parts = useParts();
  const { selected } = parts;
  const about = selected && [
    selected.value, selected.size, selected.mpn || selected.lcsc || 'no part number',
  ].filter((text, index, all) => text && all.indexOf(text) === index).join(', ');
  return (
    <div className="here">
      <p><b>{listed(references)} {references.length > 1 ? 'are' : 'is'} selected.</b>{about && ` ${about}.`}</p>
      {selected?.search && (
        <button type="button" className="link" disabled={parts.busy} onClick={() => parts.search(selected.search)}>
          Find {selected.mpn || selected.lcsc ? 'this part' : 'a part'} for {listed(references)}
        </button>
      )}
    </div>
  );
}

function SearchBox() {
  const parts = useParts();
  const search = (event: FormEvent) => {
    event.preventDefault();
    void parts.search();
  };
  return (
    <form className="row" onSubmit={search}>
      <input
        className="field" type="search" value={parts.words} aria-label="Part to find" autoComplete="off" spellCheck={false}
        placeholder="Part number, or what it does" onChange={event => parts.setWords(event.target.value)}
      />
      <button type="submit" disabled={parts.busy || !parts.words.trim()}>Find</button>
    </form>
  );
}

function Offer({ part }: { part: FoundPart }) {
  const parts = useParts();
  return (
    <li>
      <button type="button" disabled={parts.busy} onClick={() => parts.open(part)}>
        <span className="split"><b>{part.mpn}</b>{part.unit_price !== null && <span>{money(part.unit_price)}</span>}</span>
        <span className="quiet">
          {[part.manufacturer, part.package].filter(Boolean).join(', ')}
          {part.stock > 0 ? `, ${part.stock.toLocaleString()} in stock` : ', not in stock'}
        </span>
        {part.not_said.length > 0 && <span className="quiet">Its entry does not say: {part.not_said.join(', ')}</span>}
      </button>
    </li>
  );
}

function Results({ found, near }: { found: PartSearch; near: string }) {
  const dock = useDock();
  const parts = useParts();
  const number = parts.words.trim();
  return (
    <>
      {found.in_design.length > 0 && (
        <section>
          <h3>In this design</h3>
          <ul className="own">
            {found.in_design.map(one => (
              <li key={one.references.join()} className="split">
                <span>{listed(one.references)} <span className="quiet">{one.mpn || one.value}</span></span>
                <button type="button" onClick={() => dock.showInKiCad(one.references)}>Show</button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {found.in_libraries.length > 0 && (
        <section>
          <h3>In your libraries</h3>
          <ul className="own">
            {found.in_libraries.map(one => (
              <li key={one.lib_id} className="split">
                <span className="clip" title={one.description}>{one.lib_id} <span className="quiet">{one.description}</span></span>
                <button type="button" disabled={parts.busy || Boolean(hindrance(dock))} onClick={() => parts.placeSymbol(one.lib_id, near)}>Place</button>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section>
        {(found.in_design.length > 0 || found.in_libraries.length > 0) && found.found.length > 0 && <h3>At JLCPCB</h3>}
        <ul className="offers">{found.found.map(part => <Offer key={part.lcsc} part={part} />)}</ul>
        {found.notes.map(note => <p key={note} className="quiet">{note}</p>)}
        {!found.found.length && isPartNumber(number) && (
          <button type="button" disabled={parts.busy} onClick={() => parts.openNumber(number)}>Look for {number} elsewhere</button>
        )}
      </section>
    </>
  );
}

function Pictures({ part }: { part: LoadedPart }) {
  const [unit, setUnit] = useState(0);
  const units = part.symbol_pictures;
  if (!units.length && !part.footprint_picture) return null;
  return (
    <div>
      <div className="views">
        {units.length > 0 && <img className="paper" src={units[Math.min(unit, units.length - 1)]} alt={`Symbol of ${part.name}`} />}
        {part.footprint_picture && <img className="copper" src={part.footprint_picture} alt={`Footprint of ${part.name}`} />}
      </div>
      {units.length > 1 && (
        <div className="units" role="group" aria-label="Unit of the symbol">
          {units.map((_, index) => (
            <button type="button" key={index} aria-pressed={index === unit} onClick={() => setUnit(index)}>
              {String.fromCharCode(65 + index)}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function Card({ part }: { part: LoadedPart }) {
  const parts = useParts();
  const { offer, found } = parts;
  const others = (found?.found.length ?? 0) - (offer ? 1 : 0);
  const top = useRef<HTMLDivElement>(null);
  // It takes the place of a list that may be scrolled.
  useEffect(() => { top.current?.scrollIntoView({ block: 'nearest' }); }, []);
  return (
    <>
      <div className="split" ref={top}>
        <div>
          <h3>{part.name}</h3>
          <p className="quiet">{[offer?.manufacturer || part.manufacturer, offer?.package || part.package].filter(Boolean).join(', ')}</p>
        </div>
        {offer && offer.unit_price !== null && <span className="quiet">{money(offer.unit_price)}</span>}
      </div>
      <Pictures part={part} />
      {part.mismatch ? <p className="problem">{part.mismatch}</p> : (
        <ul className="facts">
          {part.has_symbol && part.has_footprint && (
            <li className="good">{part.pins === part.pads ? `${count(part.pins, 'pin')} match ${count(part.pads, 'pad')}` : `All ${count(part.pins, 'pin')} have a pad`}</li>
          )}
          {!part.has_footprint && <li className="missing">No footprint</li>}
          {part.has_model ? <li className="good">3D model</li> : <li className="missing">No 3D model</li>}
        </ul>
      )}
      {part.warnings.map(warning => <p key={warning} className="warning">{warning}</p>)}
      {part.description && <p>{part.description}</p>}
      {/^https?:/.test(part.datasheet) && <p><a href={part.datasheet} target="_blank" rel="noreferrer">Datasheet</a></p>}
      {found && others > 0 && (
        <p><button type="button" className="link" disabled={parts.busy} onClick={() => parts.close()}>{count(others, 'other part')}</button></p>
      )}
    </>
  );
}

/** Why a part cannot be placed now, if there is a reason. */
function hindrance(dock: ReturnType<typeof useDock>): string {
  if (!dock.project) return 'Open a project first. The part goes into its library.';
  if (dock.otherProject) return 'KiCad shows another project than KiAssist. Choose “Work on it” above first.';
  return '';
}

/** What is still to be done for a part that is in the schematic now. */
function Placed({ outcome }: { outcome: Outcome & { kind: 'placed' } }) {
  const dock = useDock();
  const parts = useParts();
  const { reference, left, draftId } = outcome;
  const canAsk = Boolean(dock.provider?.ready);
  const free = left?.openPins.length ?? 0;
  return (
    <>
      <div className="here">
        <p>
          <b>{reference} is in the schematic</b>{outcome.near && `, next to ${outcome.near}`}.
          {outcome.inFile && ' It is saved in the file, because the schematic is not open in KiCad.'}
        </p>
        <div className="actions">
          {!outcome.inFile && <button type="button" onClick={() => dock.showInKiCad([reference], [], [], false)}>Show</button>}
          {draftId && <button type="button" disabled={parts.busy} onClick={() => parts.undo(draftId)}>Undo</button>}
        </div>
      </div>
      {!left && <p className="quiet">Looking at what is left to do…</p>}
      {left && (left.missingUnits.length > 0 || free > 0 || left.hasBoard) && (
        <section>
          <h3>Still to do</h3>
          <ul className="own">
            {left.missingUnits.length > 0 && (
              <li className="split">
                <span>{count(left.missingUnits.length, 'unit')} of {reference} {left.missingUnits.length > 1 ? 'are' : 'is'} not placed</span>
                <button type="button" disabled={parts.busy} onClick={() => parts.placeMissingUnits()}>Place</button>
              </li>
            )}
            {free > 0 && (
              <li className="split">
                <span>{free === left.pins ? `The ${count(free, 'pin')}` : `${count(free, 'pin')} of ${left.pins}`} {free > 1 ? 'are' : 'is'} not connected</span>
                {canAsk && (
                  <button type="button" onClick={() => dock.ask(`Connect ${reference} to the rest of the schematic, as its datasheet says, and add the parts it needs. Make it a draft.`)}>
                    Draft it
                  </button>
                )}
              </li>
            )}
            {left.hasBoard && (
              <li className="split">
                <span>{reference} is not on the board</span>
                {canAsk && <button type="button" onClick={() => dock.ask('Update the board from the schematic, as a draft.')}>Draft it</button>}
              </li>
            )}
          </ul>
        </section>
      )}
    </>
  );
}

function Used({ outcome }: { outcome: Outcome & { kind: 'used' } }) {
  const parts = useParts();
  const { references, draftId } = outcome;
  return (
    <div className="here">
      <p>
        <b>{listed(references)} {references.length > 1 ? 'have' : 'has'} the part number {outcome.number}</b> now.
        {outcome.inFile && ' It is saved in the file, because the schematic is not open in KiCad.'}
      </p>
      {draftId && <div className="actions"><button type="button" disabled={parts.busy} onClick={() => parts.undo(draftId)}>Undo</button></div>}
    </div>
  );
}

export function Parts() {
  const dock = useDock();
  const parts = useParts();
  const references = useSelected();
  const { outcome, part, found } = parts;
  const names = references.join(' ');
  useEffect(() => {
    const timer = setTimeout(() => void parts.look(names ? names.split(' ') : []), 250);
    return () => clearTimeout(timer);
  }, [parts, names, dock.project]);
  const justPlaced = outcome?.kind === 'placed' && names === outcome.reference;
  const done = outcome?.kind === 'placed' || outcome?.kind === 'used';
  return (
    <div className="parts">
      {names && !justPlaced && outcome?.kind !== 'used' && <Selected references={references} />}
      {!done && <SearchBox />}
      {outcome?.kind === 'placed' && <Placed outcome={outcome} />}
      {outcome?.kind === 'used' && <Used outcome={outcome} />}
      {done && parts.warnings.map(warning => <p key={warning} className="warning">{warning}</p>)}
      {!done && part && <Card key={part.id} part={part} />}
      {!done && !part && found && <Results found={found} near={references[0] ?? ''} />}
      {!done && !part && !found && !parts.busy && (
        <p className="quiet">A part number, or what the part has to do, such as “LDO 3.3V 500mA SOT-23-5”. Only these words are sent to JLCPCB.</p>
      )}
      {done && !parts.busy && (
        <p>
          <button type="button" className="link" onClick={() => { parts.setWords(''); void parts.search(); }}>Find another part</button>
        </p>
      )}
    </div>
  );
}

function Place({ part, near }: { part: LoadedPart; near: string }) {
  const parts = useParts();
  const dock = useDock();
  const { selected, warnings, outcome } = parts;
  const reason = hindrance(dock);
  // The number of a resistor does not belong into a chip.
  const same = selected && selected.references.every(reference => prefixOf(reference) === part.prefix) ? selected : null;
  const open = dock.documents.some(document => document.kind === 'schematic');
  const label = part.mismatch ? 'Place it anyway' : near && !inKiCad ? `Place next to ${near}` : open || inKiCad ? 'Place in the sheet' : 'Place in the schematic';
  if (!part.has_symbol) {
    return (
      <>
        <p>There is no symbol for {part.name} here. KiAssist’s window can take one from a ZIP file of the maker or a CAD library.</p>
        <div className="actions"><button type="button" onClick={() => dock.openMainWindow()}>Open KiAssist</button></div>
      </>
    );
  }
  return (
    <>
      {reason && <p className="quiet">{reason}</p>}
      {warnings.map(warning => <p key={warning} className="warning">{warning}</p>)}
      {outcome?.kind === 'saved' && <p role="status"><b>Saved.</b> It is in {outcome.libId.split(':')[0]}.</p>}
      {same && <UseFor selected={same} part={part} />}
      <div className="actions">
        {part.already_there ? (
          <>
            <button type="button" className={same ? '' : 'primary'} disabled={Boolean(reason)} onClick={() => parts.place('use', near)}>{label}</button>
            {outcome?.kind !== 'saved' && (
              <button type="button" disabled={Boolean(reason)} onClick={() => parts.place('replace', near)}>Replace it first</button>
            )}
          </>
        ) : (
          <>
            <button type="button" className={same ? '' : 'primary'} disabled={Boolean(reason)} onClick={() => parts.place('', near)}>{label}</button>
            <button type="button" disabled={Boolean(reason)} onClick={() => parts.save()}>Only save</button>
          </>
        )}
      </div>
      {!reason && outcome?.kind !== 'saved' && (
        <p className="quiet">
          {part.already_there ? `This project has it already, in ${part.library}.` : `Goes into this project, ${part.library}.`}
          {!open && !inKiCad && ' The schematic is not open in KiCad, so it goes into its file.'}
        </p>
      )}
    </>
  );
}

function UseFor({ selected, part }: { selected: SelectedPart; part: LoadedPart }) {
  const parts = useParts();
  const number = parts.offer?.mpn || part.mpn;
  const names = listed(selected.references);
  const size = /(?:^|\D)(01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)(?:\D|$)/.exec(parts.offer?.package || part.package)?.[1];
  const other = size && selected.size && size !== selected.size;
  if (selected.mpn.toUpperCase() === number.toUpperCase()) return <p className="quiet">{names} {selected.references.length > 1 ? 'have' : 'has'} this part number already.</p>;
  return (
    <>
      {other && <p className="warning">This part is {size}, but {names} {selected.references.length > 1 ? 'have' : 'has'} a footprint for {selected.size}.</p>}
      <button type="button" className="primary" onClick={() => parts.useFor(selected.references)}>Use for {names}</button>
      <p className="quiet">Writes {number} into {names}. The footprint stays {selected.package || 'empty'}.</p>
    </>
  );
}

/** What can be done with the part, at the bottom of the dock. */
export function PartActions() {
  const parts = useParts();
  const near = useSelected()[0] ?? '';
  const { outcome, part, problem } = parts;
  const shown = parts.busy || problem || outcome?.kind === 'placing' || (part && (!outcome || outcome.kind === 'saved'));
  if (!shown) return null;
  return (
    <div className="do">
      {problem && !parts.busy && <p className="problem" role="alert">{problem}</p>}
      {parts.busy ? (
        <div className="row">
          <span className="grow" role="status">{parts.stage || 'Working'}{!/[….]$/.test(parts.stage) && '…'}</span>
          <button type="button" onClick={() => parts.stop()}>Stop</button>
        </div>
      ) : outcome?.kind === 'placing' ? (
        <div className="row">
          <p className="grow" role="status"><b>On your cursor.</b> Click in the sheet to set it down. Esc puts it back.</p>
          <button type="button" onClick={() => parts.back()}>Done</button>
        </div>
      ) : part && (!outcome || outcome.kind === 'saved') && <Place part={part} near={near} />}
    </div>
  );
}
