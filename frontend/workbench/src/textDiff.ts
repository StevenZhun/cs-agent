export type DiffSegmentType = 'equal' | 'insert' | 'delete'

export interface DiffSegment {
  type: DiffSegmentType
  text: string
}

export interface TextDiffResult {
  segments: DiffSegment[]
  addedChars: number
  removedChars: number
  hasChanges: boolean
}

const TOKEN_PATTERN = /[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*|\r\n|\s+|./gu
const MAX_LCS_CELLS = 250_000

function tokenize(text: string): string[] {
  if (!text) return []
  return text.match(TOKEN_PATTERN) ?? []
}

function tokenizeLines(text: string): string[] {
  if (!text) return []
  return text.split(/(?<=\n)/)
}

function pushSegment(
  segments: DiffSegment[],
  type: DiffSegmentType,
  text: string,
): void {
  if (!text) return
  const last = segments[segments.length - 1]
  if (last && last.type === type) {
    last.text += text
  } else {
    segments.push({ type, text })
  }
}

function diffTokens(a: string[], b: string[]): DiffSegment[] {
  let start = 0
  const minLen = Math.min(a.length, b.length)
  while (start < minLen && a[start] === b[start]) {
    start += 1
  }

  let endA = a.length
  let endB = b.length
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA -= 1
    endB -= 1
  }

  const segments: DiffSegment[] = []
  if (start > 0) {
    pushSegment(segments, 'equal', a.slice(0, start).join(''))
  }

  const midA = a.slice(start, endA)
  const midB = b.slice(start, endB)
  const m = midA.length
  const n = midB.length

  if (m === 0 && n > 0) {
    pushSegment(segments, 'insert', midB.join(''))
  } else if (n === 0 && m > 0) {
    pushSegment(segments, 'delete', midA.join(''))
  } else if (m > 0 && n > 0) {
    if (m * n <= MAX_LCS_CELLS) {
      const cols = n + 1
      const dp = new Int32Array((m + 1) * cols)
      for (let i = m - 1; i >= 0; i -= 1) {
        const rowOffset = i * cols
        const nextRowOffset = (i + 1) * cols
        for (let j = n - 1; j >= 0; j -= 1) {
          if (midA[i] === midB[j]) {
            dp[rowOffset + j] = dp[nextRowOffset + j + 1] + 1
          } else {
            const down = dp[nextRowOffset + j]
            const right = dp[rowOffset + j + 1]
            dp[rowOffset + j] = down >= right ? down : right
          }
        }
      }

      let i = 0
      let j = 0
      while (i < m && j < n) {
        if (midA[i] === midB[j]) {
          pushSegment(segments, 'equal', midA[i])
          i += 1
          j += 1
        } else if (dp[(i + 1) * cols + j] >= dp[i * cols + j + 1]) {
          pushSegment(segments, 'delete', midA[i])
          i += 1
        } else {
          pushSegment(segments, 'insert', midB[j])
          j += 1
        }
      }
      while (i < m) {
        pushSegment(segments, 'delete', midA[i])
        i += 1
      }
      while (j < n) {
        pushSegment(segments, 'insert', midB[j])
        j += 1
      }
    } else {
      pushSegment(segments, 'delete', midA.join(''))
      pushSegment(segments, 'insert', midB.join(''))
    }
  }

  if (endA < a.length) {
    pushSegment(segments, 'equal', a.slice(endA).join(''))
  }
  return segments
}

/** 计算原文（AI 建议）与编辑后文本（输入框内容）的实时 Diff 片段与字数统计。 */
export function computeTextDiff(
  originalText: string,
  editedText: string,
): TextDiffResult {
  if (originalText === editedText) {
    return {
      segments: originalText ? [{ type: 'equal', text: originalText }] : [],
      addedChars: 0,
      removedChars: 0,
      hasChanges: false,
    }
  }

  const tokensA = tokenize(originalText)
  const tokensB = tokenize(editedText)
  const segments =
    tokensA.length * tokensB.length > MAX_LCS_CELLS * 2
      ? diffTokens(tokenizeLines(originalText), tokenizeLines(editedText))
      : diffTokens(tokensA, tokensB)

  let addedChars = 0
  let removedChars = 0
  for (const seg of segments) {
    if (seg.type === 'insert') {
      addedChars += seg.text.replace(/\s+/g, '').length
    } else if (seg.type === 'delete') {
      removedChars += seg.text.replace(/\s+/g, '').length
    }
  }

  return {
    segments,
    addedChars,
    removedChars,
    hasChanges: segments.some((seg) => seg.type !== 'equal'),
  }
}
