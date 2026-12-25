/** The check of the design: what was found, with evidence, and what was not looked at. */
import { useState } from 'react';
import {
  ROUTE_REQUEST, SEVERITY, countFindings, fixRequest, fixShown, groupFindings, inOneLine, leftToDo, mistakesOf, placeOf,
} from '../shared/findings';
import type { DesignReview, Finding } from '../types/backend';
import { useBoard } from './boardStore';
import { nameOf, useDock } from './store';

function Dismiss({ finding, onClose }: { finding: Finding; onClose: () => void }) {
  const dock = useDock();
  const [reason, setReason] = useState('');
  return (
    <form
      className="reason"
      onSubmit={(event) => { event.preventDefault(); void dock.dismiss(finding.id, reason).then(onClose); }}
      onKeyDown={(event) => { if (event.key === 'Escape') onClose(); }}
    >
      <input
        className="field" type="text" autoFocus value={reason} aria-label="Why is it right as it is?"
        placeholder="Why is it right as it is? (optional)" onChange={event => setReason(event.target.value)}
      />
      <button type="submit">Dismiss</button>
      <button type="button" onClick={onClose}>Cancel</button>
    </form>
  );
}

function Entry({ finding }: { finding: Finding }) {
  const dock = useDock();
  const [dismissing, setDismissing] = useState(false);
  const place = placeOf(finding);
  return (
    <li className={`finding ${finding.severity}`}>
      <p><b>{SEVERITY[finding.severity]}</b> {finding.message}</p>
      {finding.evidence.length > 0 && (
        <ul className="evidence">{finding.evidence.map((fact, index) => <li key={index}>{fact}</li>)}</ul>
      )}
      {finding.fix && <p className="quiet">{finding.fix}</p>}
      {dismissing ? <Dismiss finding={finding} onClose={() => setDismissing(false)} /> : (
        <div className="actions">
          {place && <button type="button" onClick={() => dock.showInKiCad(...place)}>Show</button>}
          {dock.waits(fixRequest(finding)) ? <span className="quiet" role="status">Starts after the running reply</span> : (
            <button type="button" onClick={() => dock.ask(fixRequest(finding), fixShown(finding))}>Fix as a draft</button>
          )}
          <button type="button" onClick={() => setDismissing(true)}>Dismiss</button>
        </div>
      )}
    </li>
  );
}

function Findings({ findings }: { findings: Finding[] }) {
  return groupFindings(findings).map(({ kind, findings: entries, folded }) => {
    const list = <ul className="findings">{entries.map(finding => <Entry key={finding.id} finding={finding} />)}</ul>;
    if (!folded) return <div key={kind}>{list}</div>;
    return (
      <details key={kind} className={`kind ${entries[0].severity}`}>
        <summary><b>{SEVERITY[entries[0].severity]}</b> {entries[0].message} <span className="quiet">and {entries.length - 1} more of this kind</span></summary>
        {list}
      </details>
    );
  });
}

/** What is not a mistake, but still to be done on the board. */
function LeftToDo({ findings }: { findings: Finding[] }) {
  const dock = useDock();
  const board = useBoard();
  const left = leftToDo(findings);
  const updateBoard = () => {
    dock.show('board');
    void board.draftUpdate();
  };
  if (!left.length) return null;
  return (
    <>
      <h3>Left to do on the board</h3>
      <ul className="findings">
        {left.map(work => (
          <li key={work.id} className="finding">
            <p><b>{work.title}</b><br /><span className="quiet">{work.about}</span></p>
            <details className="more">
              <summary className="quiet">Show {work.findings.length > 1 ? 'them' : 'it'}</summary>
              <ul>
                {work.findings.map((finding) => {
                  const place = placeOf(finding);
                  return (
                    <li key={finding.id}>
                      {inOneLine(finding)}{' '}
                      {place && <button type="button" className="link" onClick={() => dock.showInKiCad(...place)}>Show</button>}
                    </li>
                  );
                })}
              </ul>
            </details>
            <div className="actions">
              {work.id === 'unrouted'
                ? <button type="button" disabled={!dock.provider?.ready} onClick={() => dock.ask(ROUTE_REQUEST)}>{work.action}</button>
                : <button type="button" disabled={!dock.hasBoardPage} onClick={updateBoard}>{work.action}</button>}
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

function Lines({ title, lines, open = false }: { title: string; lines: string[]; open?: boolean }) {
  if (!lines.length) return null;
  return (
    <details className="more" open={open}>
      <summary>{title} ({lines.length})</summary>
      <ul>{lines.map((line, index) => <li key={index}>{line}</li>)}</ul>
    </details>
  );
}

function Result({ check }: { check: DesignReview }) {
  const dock = useDock();
  return (
    <>
      {check.error && <p className="problem" role="alert">{check.error}</p>}
      {dock.checkOutdated && <p className="warning">The design changed after this check. Check again to see how it is now.</p>}
      {(check.finished || check.findings.length > 0) && (
        <p><b>{countFindings(check.findings)}</b>{check.finished && !check.with_model && <span className="quiet">. The assistant did not look at it.</span>}</p>
      )}
      <Findings findings={mistakesOf(check.findings)} />
      <LeftToDo findings={check.findings} />
      <Lines title="Not checked" lines={check.not_checked} open={check.not_checked.length < 6} />
      <Lines title="Checked" lines={check.checked} />
      <Lines title="Remarks of the assistant that were not true" lines={check.dropped} />
      {check.dismissed.length > 0 && (
        <details className="more">
          <summary>Dismissed ({check.dismissed.length})</summary>
          <ul>
            {check.dismissed.map(finding => (
              <li key={finding.id}>
                {finding.message} <span className="quiet">{finding.reason || 'No reason given.'}</span>{' '}
                <button type="button" className="link" onClick={() => dock.restore(finding.id)}>Bring back</button>
              </li>
            ))}
          </ul>
        </details>
      )}
      {check.tokens > 0 && <p className="quiet">{check.model} used {check.tokens.toLocaleString()} tokens.</p>}
    </>
  );
}

export function Check() {
  const dock = useDock();
  const { check } = dock;
  const running = Boolean(check?.running);
  return (
    <div className="check">
      {running ? (
        <div className="row">
          <span className="grow" role="status">
            {check!.stage}…{check!.with_model && check!.topics_done > 0 && ` ${check!.topics_done} of ${check!.topics} topics done`}
          </span>
          <button type="button" onClick={() => dock.stopCheck()}>Stop</button>
        </div>
      ) : (
        <>
          <p className="quiet">
            {check?.path ? `Last checked: ${nameOf(check.path)}.` : 'Looks for mistakes with ERC, DRC, electrical rules and your requirements. Your design is not changed.'}
          </p>
          <div className="actions">
            <button type="button" className="primary" disabled={!dock.project} onClick={() => dock.startCheck(false)}>
              {check?.path ? 'Check again' : 'Check the design'}
            </button>
            <button
              type="button" disabled={!dock.project || !dock.provider?.ready} onClick={() => dock.startCheck(true)}
              title="Reads datasheets and compares them with the schematic. Takes some minutes and uses tokens."
            >With the assistant</button>
          </div>
        </>
      )}
      {check?.path && <Result check={check} />}
    </div>
  );
}
