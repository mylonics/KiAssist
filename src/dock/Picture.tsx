/** A sheet or board as KiCad draws it, with the changes marked. */
import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from 'react';
import type { DraftPicture, PictureComment } from '../types/backend';

type Box = [number, number, number, number];

const pageOf = (picture: DraftPicture): Box => [0, 0, picture.width, picture.height];

function Marks({ picture }: { picture: DraftPicture }) {
  return picture.marks.map((mark, index) => (
    <rect
      key={index} className={`mark ${mark.kind}`} x={mark.x} y={mark.y} width={mark.width} height={mark.height}
      rx={0.5} vectorEffect="non-scaling-stroke"
    />
  ));
}

function Pins({ comments, size }: { comments: PictureComment[]; size: number }) {
  return comments.map((comment, index) => (
    <g key={index} className="pin" transform={`translate(${comment.x} ${comment.y})`}>
      <circle r={size} />
      <text y={size * 0.36} fontSize={size * 1.1} textAnchor="middle">{index + 1}</text>
    </g>
  ));
}

function Drawing({ picture, box, marks, comments = [] }: { picture: DraftPicture; box: Box; marks: boolean; comments?: PictureComment[] }) {
  return (
    <svg className={picture.board ? 'copper' : undefined} viewBox={box.join(' ')} role="img" aria-label={`${picture.title}${marks ? ', with the changes marked' : ''}`}>
      <image href={picture.image} x={0} y={0} width={picture.width} height={picture.height} />
      {marks && <Marks picture={picture} />}
      <Pins comments={comments} size={Math.max(box[2], box[3] * 1.4) * 0.013} />
    </svg>
  );
}

/** The part of the page that changes. */
export function ChangePicture({ picture }: { picture: DraftPicture }) {
  return <div className="picture"><Drawing picture={picture} box={picture.view} marks /></div>;
}

/** A picture to move around in: drag, scroll to zoom, or use the buttons.  A click tells `onPick` where. */
export function PictureViewer({ picture, marks, comments, onPick, children }: {
  picture: DraftPicture; marks: boolean; comments?: PictureComment[]; onPick?: (x: number, y: number) => void; children?: ReactNode;
}) {
  const [box, setBox] = useState<Box>(picture.view);
  const area = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; y: number; box: Box } | null>(null);

  useEffect(() => setBox(picture.view), [picture.title, picture.view.join()]);

  /** Millimetres of the drawing for one pixel of the screen. */
  const scale = (current: Box) => {
    const { width, height } = area.current!.getBoundingClientRect();
    return Math.max(current[2] / width, current[3] / height);
  };

  const zoom = (factor: number, at?: { x: number; y: number }) => setBox((current) => {
    const [x, y, width, height] = current;
    const size = Math.min(Math.max(width * factor, 5), picture.width * 3);
    const used = size / width;
    const rect = area.current!.getBoundingClientRect();
    const mm = scale(current);
    // The drawing is centred in the area.
    const px = at ? x + width / 2 + (at.x - rect.left - rect.width / 2) * mm : x + width / 2;
    const py = at ? y + height / 2 + (at.y - rect.top - rect.height / 2) * mm : y + height / 2;
    return [px - (px - x) * used, py - (py - y) * used, size, height * used];
  });

  useEffect(() => {
    const element = area.current!;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      zoom(Math.exp(Math.min(Math.max(event.deltaY, -60), 60) * 0.004), { x: event.clientX, y: event.clientY });
    };
    element.addEventListener('wheel', onWheel, { passive: false });
    return () => element.removeEventListener('wheel', onWheel);
  });

  const onPointerDown = (event: PointerEvent) => {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, y: event.clientY, box };
  };
  const onPointerMove = (event: PointerEvent) => {
    if (!drag.current) return;
    const { x, y, box: from } = drag.current;
    const mm = scale(from);
    setBox([from[0] - (event.clientX - x) * mm, from[1] - (event.clientY - y) * mm, from[2], from[3]]);
  };
  const stop = (event: PointerEvent) => {
    const from = drag.current;
    drag.current = null;
    if (!onPick || !from || Math.hypot(event.clientX - from.x, event.clientY - from.y) > 4) return;
    const matrix = area.current!.querySelector('svg')!.getScreenCTM();
    if (!matrix) return;
    const { x, y } = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
    onPick(Math.round(x * 10) / 10, Math.round(y * 10) / 10);
  };

  return (
    <div className="viewer">
      <div
        ref={area} className={`viewer-area${onPick ? ' picking' : ''}`}
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={stop} onPointerCancel={() => { drag.current = null; }}
      >
        <Drawing picture={picture} box={box} marks={marks} comments={comments} />
      </div>
      <div className="viewer-tools">
        {children}
        <span className="group">
          <button type="button" onClick={() => zoom(0.7)} aria-label="Zoom in">+</button>
          <button type="button" onClick={() => zoom(1 / 0.7)} aria-label="Zoom out">−</button>
          <button type="button" onClick={() => setBox(picture.view)}>Changes</button>
          <button type="button" onClick={() => setBox(pageOf(picture))}>Whole page</button>
        </span>
      </div>
    </div>
  );
}
