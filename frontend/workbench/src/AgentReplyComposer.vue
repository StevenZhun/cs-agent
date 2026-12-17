<script setup lang="ts">
const reply = defineModel<string>({ required: true })
defineProps<{ loading: boolean; sending: boolean }>()
defineEmits<{ generate: []; send: [] }>()
</script>

<template>
  <div class="reply-composer">
    <a-textarea
      v-model="reply"
      :auto-size="{ minRows: 4, maxRows: 8 }"
      :max-length="4000"
      show-word-limit
      placeholder="输入人工回复，或生成 AI 建议后编辑"
    />
    <a-space wrap>
      <a-button
        :loading="loading"
        :disabled="sending"
        @click="$emit('generate')"
        >生成参考建议</a-button
      >
      <a-button
        type="primary"
        :loading="sending"
        :disabled="!reply.trim()"
        @click="$emit('send')"
        >发送人工回复</a-button
      >
    </a-space>
  </div>
</template>
