// Server-sent-event helpers shared by chat, research, group chat and live-resume.

export const newId = () => crypto.randomUUID().replaceAll('-', '').slice(0, 24);

// Splits a text buffer into SSE frames, calls onEvent(json) per frame, returns the unfinished rest.
export function parseSSE(buffer, onEvent) {
  const frames = buffer.split(/\r?\n\r?\n/);
  const rest = frames.pop() || '';
  for (const frame of frames) {
    const data = frame
      .split(/\r?\n/)
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trim())
      .join('\n');
    if (!data || data === '[DONE]') continue;
    try { onEvent(JSON.parse(data)); } catch { /* ignore malformed frame */ }
  }
  return rest;
}

// Reads a fetch Response body as SSE. onChunk runs after every network chunk is parsed.
export async function readSSE(response, onEvent, onChunk) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    buffer = parseSSE(buffer, onEvent);
    if (onChunk) onChunk();
  }
}

// Events that are shown in the Activity panel instead of the answer text.
const ACTIVITY_EVENTS = new Set([
  'usage', 'connected', 'tool', 'tool_start', 'route', 'routing', 'try', 'next', 'skip', 'note',
  'source_discovered', 'handoff', 'finding', 'retry', 'fail', 'error', 'degraded',
  'orchestration_done', 'research_done', 'warn',
]);

export const createStreamState = () => ({ answer: '', reasoning: '', activity: [] });

// Folds one SSE payload (nova event or OpenAI-style chunk) into the mutable stream state.
export function applyStreamEvent(state, event) {
  const ev = event.nova || event;
  if (ev && ev.event) {
    if (ACTIVITY_EVENTS.has(ev.event)) state.activity.push(ev);
    if (ev.event === 'replace_content' || ev.event === 'research_answer') {
      state.answer = ev.content || ev.answer || state.answer;
    } else if (ev.event === 'agent_message') {
      state.answer += (state.answer ? '\n\n' : '') + '### ' + (ev.agent || 'Agent') + '\n\n' + (ev.content || '');
    } else if (ev.event === 'answer_delta') {
      state.answer += ev.text || ev.delta || '';
    }
    return;
  }
  const delta = event.choices?.[0]?.delta || {};
  if (delta.content) state.answer += delta.content;
  const reasoning = delta.reasoning || delta.reasoning_content;
  if (reasoning) state.reasoning += reasoning;
}
