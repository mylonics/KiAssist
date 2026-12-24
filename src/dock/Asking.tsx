/** What the assistant asks: questions with options, a plan to agree to, and whether to go on. */
import { useState } from 'react';
import type { AskedQuestion, Plan, RunQuestion } from '../types/backend';
import { useDock } from './store';

const SIGNS = { open: '○', doing: '◐', done: '✓', skipped: '–' } as const;
const STATES = { open: 'open', doing: 'in progress', done: 'done', skipped: 'skipped' } as const;

function Steps({ plan }: { plan: Plan }) {
  return (
    <ol className="plan-steps">
      {plan.steps.map((step, index) => (
        <li key={index} className={step.state}>
          <span role="img" aria-label={STATES[step.state]}>{SIGNS[step.state]}</span>
          <span>{step.text}{step.note && <em> {step.note}</em>}</span>
        </li>
      ))}
    </ol>
  );
}

/** The plan as a checklist.  Folded, it shows the step that is worked on. */
export function PlanProgress({ plan, open = false }: { plan: Plan; open?: boolean }) {
  const done = plan.steps.filter(step => step.state === 'done' || step.state === 'skipped').length;
  const current = plan.steps.find(step => step.state === 'doing');
  return (
    <details className="plan" open={open}>
      <summary>
        <b>{plan.title}</b>
        <span className="quiet">{done} of {plan.steps.length}{current && `: ${current.text}`}</span>
      </summary>
      <Steps plan={plan} />
    </details>
  );
}

function PlanCard({ plan, onAnswer, waiting }: { plan: Plan; onAnswer: (allow: boolean, reason: string) => void; waiting: boolean }) {
  const [wish, setWish] = useState('');
  return (
    <section className="card approval" aria-label="Plan">
      <h3>{plan.title}</h3>
      <p className="quiet">Nothing is done yet. Is this the way to go?</p>
      <ol className="plan-list">{plan.steps.map((step, index) => <li key={index}>{step.text}</li>)}</ol>
      {plan.assumptions.length > 0 && (
        <div>
          <p><b>Taken for granted</b></p>
          <ul className="bullets">{plan.assumptions.map((entry, index) => <li key={index}>{entry}</li>)}</ul>
        </div>
      )}
      <textarea
        className="field" rows={2} value={wish} aria-label="What should be different?" placeholder="What should be different?"
        onChange={event => setWish(event.target.value)}
      />
      <div className="actions">
        <button type="button" className={wish.trim() ? '' : 'primary'} disabled={waiting} onClick={() => onAnswer(true, wish)}>
          {wish.trim() ? 'Start, with this in mind' : 'Start'}
        </button>
        <button type="button" className={wish.trim() ? 'primary' : ''} disabled={waiting} onClick={() => onAnswer(false, wish)}>
          {wish.trim() ? 'Change the plan' : 'Not this'}
        </button>
      </div>
    </section>
  );
}

function OneQuestion({ asked, name, value, onChange }: { asked: AskedQuestion; name: string; value: string[]; onChange: (value: string[]) => void }) {
  const labels = asked.options.map(option => option.label);
  const own = value.find(entry => !labels.includes(entry)) ?? '';
  const chosen = value.filter(entry => labels.includes(entry));
  const choose = (label: string) => {
    if (!asked.several) onChange(chosen.includes(label) ? [] : [label]);
    else onChange([...(chosen.includes(label) ? chosen.filter(entry => entry !== label) : [...chosen, label]), ...(own ? [own] : [])]);
  };
  return (
    <fieldset>
      <legend>{asked.question}</legend>
      {asked.why && <p className="quiet">{asked.why}</p>}
      {asked.options.map(option => (
        <label key={option.label} className="option">
          <input
            type={asked.several ? 'checkbox' : 'radio'} name={name} checked={chosen.includes(option.label)}
            onChange={() => choose(option.label)}
          />
          <span>{option.label}{option.description && <span className="quiet"> {option.description}</span>}</span>
        </label>
      ))}
      <input
        className="field" type="text" value={own} aria-label={`Another answer to: ${asked.question}`}
        placeholder={labels.length ? 'Something else' : asked.default || 'Your answer'}
        onChange={event => onChange([...(asked.several ? chosen : []), ...(event.target.value ? [event.target.value] : [])])}
      />
    </fieldset>
  );
}

function Questions({ id, questions, onAnswer, waiting }: {
  id: string; questions: AskedQuestion[]; onAnswer: (answers: string[] | null) => void; waiting: boolean;
}) {
  const [values, setValues] = useState<string[][]>(() => questions.map(() => []));
  const given = values.some(value => value.length);
  return (
    <section className="card approval" aria-label="Question">
      {questions.map((asked, index) => (
        <OneQuestion
          key={index} asked={asked} name={`${id}-${index}`} value={values[index]}
          onChange={value => setValues(values.map((entry, other) => (other === index ? value : entry)))}
        />
      ))}
      <div className="actions">
        <button type="button" className="primary" disabled={waiting || !given} onClick={() => onAnswer(values.map(value => value.join(', ')))}>
          Answer
        </button>
        <button type="button" disabled={waiting} onClick={() => onAnswer(null)}>You decide</button>
      </div>
    </section>
  );
}

function Budget({ steps, onAnswer, waiting }: { steps: number; onAnswer: (allow: boolean) => void; waiting: boolean }) {
  return (
    <section className="card approval" aria-label="Go on?">
      <h3>Go on?</h3>
      <p>The assistant took {steps} steps and is not finished.</p>
      <div className="actions">
        <button type="button" className="primary" disabled={waiting} onClick={() => onAnswer(true)}>Go on</button>
        <button type="button" disabled={waiting} onClick={() => onAnswer(false)}>Stop and sum up</button>
      </div>
    </section>
  );
}

/** The card for the question that a run waits for. */
export function Asking({ question }: { question: RunQuestion }) {
  const dock = useDock();
  const [waiting, setWaiting] = useState(false);
  const send = async (answer: Parameters<typeof dock.answerQuestion>[0]) => {
    setWaiting(true);
    if (!await dock.answerQuestion(answer)) setWaiting(false);
  };
  const decide = (allow: boolean, reason = '') => send({ decision: allow ? 'allow' : 'deny', reason });
  if (question.kind === 'budget') return <Budget steps={question.steps} onAnswer={decide} waiting={waiting} />;
  if (question.kind === 'plan') return <PlanCard plan={question.plan} onAnswer={decide} waiting={waiting} />;
  return <Questions id={question.id} questions={question.questions} onAnswer={answers => send({ answers })} waiting={waiting} />;
}
