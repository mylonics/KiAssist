import { createApp } from 'vue';
// First, so that a component can change what they say.
import './shared/theme.css';
import './shared/chat.css';
import './shared/review.css';
import './window.css';
import App from './App.vue';

const app = createApp(App);

app.config.errorHandler = (err, _instance, info) => {
  console.error(`[Vue Error] ${info}:`, err);
};

app.mount('#app');
