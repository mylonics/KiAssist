import { createApp } from 'vue';
// First, so that a component can change what they say.
import '../shared/theme.css';
import '../shared/chat.css';
import '../shared/review.css';
import './dock.css';
import { hasBackend, place } from '../shared/backend';
import Dock from './Dock.vue';
import Review from './Review.vue';
import { startDock } from './useDock';

const root = document.getElementById('dock')!;
if (hasBackend()) {
  document.title = place === 'review' ? 'KiAssist review' : 'KiAssist dock';
  startDock();
  createApp(place === 'review' ? Review : Dock).mount(root);
} else {
  root.innerHTML = '<p class="notice">Open this page from KiAssist or KiCad. Its address is not complete.</p>';
}
