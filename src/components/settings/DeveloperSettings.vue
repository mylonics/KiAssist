<script setup lang="ts">
/** Settings: what is only useful to somebody who works on KiAssist, or looks for a mistake in it. */
import { useWindow } from '../../composables/useWindow';

const { forDevelopers, setForDevelopers } = useWindow();
</script>

<template>
  <label class="option">
    <input type="checkbox" role="switch" :checked="forDevelopers" @change="setForDevelopers(($event.target as HTMLInputElement).checked)">
    <span>
      <b>Show the log</b><br>
      <span class="quiet">
        Beside each page: what is sent to the model and what comes back, and the calls between this window and the program. In the
        chat, questions and replies lead to their place in it, and “Raw” sends a message without instructions and tools.
      </span>
    </span>
  </label>
</template>
