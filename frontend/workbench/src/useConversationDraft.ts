import { computed, reactive } from 'vue'

/** 只在当前工作台内保留未发文字。切换会话不会互相覆盖，退出后随组件释放。 */
export function useConversationDraft(currentId: () => string | undefined) {
  const drafts = reactive(new Map<string, string>())
  const draft = computed({
    get: () => drafts.get(currentId() ?? '') ?? '',
    set: (text: string) => {
      const id = currentId()
      if (!id) return
      if (text) drafts.set(id, text)
      else drafts.delete(id)
    },
  })

  /** 请求完成时可能已切换会话或继续输入，只清理本次实际提交的文本。 */
  function clearOnSuccess() {
    const id = currentId()
    const submitted = draft.value
    return () => {
      if (id && drafts.get(id) === submitted) drafts.delete(id)
    }
  }

  return { draft, clearOnSuccess }
}
