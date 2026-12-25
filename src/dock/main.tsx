import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { hasBackend, place } from '../shared/backend';
import 'highlight.js/styles/github.css';
import './dock.css';
import { Dock } from './Dock';
import { Review } from './Review';
import { parts } from './partsStore';
import { dock } from './store';

const root = createRoot(document.getElementById('dock')!);
if (hasBackend()) {
  dock.start();
  parts.start();
  document.title = place === 'review' ? 'KiAssist review' : 'KiAssist dock';
  root.render(<StrictMode>{place === 'review' ? <Review /> : <Dock />}</StrictMode>);
} else {
  root.render(<p className="notice">Open this page from KiAssist or KiCad. Its address is not complete.</p>);
}
