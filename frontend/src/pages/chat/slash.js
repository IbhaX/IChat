import { api, json } from '../../lib/api';

const reply = (text) => ({ role: 'assistant', text, t: Date.now() });

// Runs a /command. Returns true when the prompt was a command (handled), false otherwise.
export async function runSlash(prompt, { messages, setMessages, persist, setError }) {
  const append = async (text) => {
    const next = [...messages, reply(text)];
    setMessages(next);
    await persist(next);
  };
  const guarded = async (fn) => { try { await fn(); } catch (e) { setError(e.message); } return true; };

  if (prompt === '/clear') { setMessages([]); await persist([]); setError(''); return true; }
  if (prompt === '/summary') {
    const recent = messages.slice(-8).map((m) => `${m.role}: ${(m.text || '').slice(0, 180)}`).join('\n');
    await append(messages.length ? `Conversation summary\n\n${recent}` : 'There are no messages to summarize.');
    return true;
  }
  if (prompt === '/export') {
    const body = messages.map((m) => `## ${m.role === 'user' ? 'You' : 'iChat'}\n\n${m.text || ''}`).join('\n\n---\n\n');
    const url = URL.createObjectURL(new Blob([body], { type: 'text/markdown;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url; a.download = 'ichat-conversation.md'; a.click();
    URL.revokeObjectURL(url);
    return true;
  }
  if (prompt.startsWith('/remember')) {
    const fact = prompt.slice(9).trim();
    if (!fact) { setError('Usage: /remember <fact>'); return true; }
    return guarded(async () => {
      await api('/admin/memories', json('POST', { content: fact }));
      await append(`Saved to long-term memory: “${fact}”`);
    });
  }
  if (prompt === '/memories') {
    return guarded(async () => {
      const list = await api('/admin/memories');
      await append(Array.isArray(list) && list.length
        ? 'Saved memories\n\n' + list.map((m) => `- [${m.id}] ${m.content}`).join('\n')
        : 'No saved memories yet. Use /remember <fact>.');
    });
  }
  if (prompt.startsWith('/forget')) {
    const id = prompt.slice(7).trim();
    if (!/^\d+$/.test(id)) { setError('Usage: /forget <memory id>'); return true; }
    return guarded(async () => {
      await api('/admin/memories/' + id, { method: 'DELETE' });
      await append(`Memory ${id} deleted.`);
    });
  }
  if (prompt.startsWith('/')) {
    setError('Unknown command. Try /summary, /export, /clear, /remember, /memories or /forget.');
    return true;
  }
  return false;
}
