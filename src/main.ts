import { createApp } from 'vue';
import App from './App.vue';
import './shared/theme.css';
import './shared/chat.css';
import './window.css';

const app = createApp(App);

app.config.errorHandler = (err, _instance, info) => {
  console.error(`[Vue Error] ${info}:`, err);
};

app.mount('#app');
