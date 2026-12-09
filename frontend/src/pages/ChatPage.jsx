import React, { useEffect, useMemo, useRef, useState } from 'react';
import { api, stream, streamGet, json } from '../lib/api';
import { newId, readSSE, createStreamState, applyStreamEvent } from './chat/sse';
import { usePersistedState } from './chat/storage';
import { runSlash } from './chat/slash';
import {
  resolveModel, parseMentions, buildSkillPrompt, autoAgentForQuery, buildRequest, readAttachments,
} from './chat/request';
import ChatSidebar from './chat/ChatSidebar';
import ChatToolbar from './chat/ChatToolbar';
import GroupControls from './chat/GroupControls';
import MessageList from './chat/MessageList';
import Composer from './chat/Composer';

const asList = (v, key) => (Array.isArray(v) ? v : (v?.data || v?.[key] || []));
const conversationName = (msgs, fallback) => msgs.find((m) => m.role === 'user')?.text?.slice(0, 34) || fallback;

export default function ChatPage() {
  // ---- server data
  const [models, setModels] = useState([]);
  const [agents, setAgents] = useState([]);
  const [characters, setCharacters] = useState([]);
  const [conversations, setConversations] = useState([]);

  // ---- persisted preferences
  const [current, setCurrent] = usePersistedState('ichat_current_conversation', { initial: newId });
  const [groupMode, setGroupMode] = usePersistedState('ichat_group_mode', { initial: false, parse: (v) => v === '1', serialize: (v) => (v ? '1' : '0') });
  const [groupAgents, setGroupAgents] = usePersistedState('ichat_group_agents', {
    initial: [], parse: (v) => { try { return JSON.parse(v); } catch { return []; } }, serialize: JSON.stringify,
  });
  const [multiMode, setMultiMode] = usePersistedState('ichat_group_strategy', { initial: 'parallel' });
  const [roleplayId, setRoleplayId] = usePersistedState('ichat_roleplay_character', { initial: '', serialize: (v) => v });

  // ---- chat state
  const [model, setModel] = useState('auto');
  const [agent, setAgent] = useState('');
  const [depth, setDepth] = useState('standard');
  const [mode, setMode] = useState('chat');
  const [messages, setMessages] = useState([]);
  const [text, setText] = useState('');
  const [files, setFiles] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [resumeAvailable, setResumeAvailable] = useState(false);

  // ---- ui state
  const [sidebar, setSidebar] = useState(false);
  const [historyQuery, setHistoryQuery] = useState('');
  const [voiceListening, setVoiceListening] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [mentionOptions, setMentionOptions] = useState([]);
  const [mentionOpen, setMentionOpen] = useState(false);

  const abort = useRef(null);
  const scroll = useRef(null);
  const input = useRef(null);
  const focusInput = () => input.current?.focus();

  const selectedModel = useMemo(() => models.find((m) => (m.id || m.name) === model), [models, model]);
  const visibleConversations = useMemo(
    () => conversations.filter((c) => (c.name || '').toLowerCase().includes(historyQuery.toLowerCase())),
    [conversations, historyQuery],
  );

  // ---- loading
  const refresh = async () => {
    try {
      const [m, c, a, ch] = await Promise.all([
        api('/v1/models?usable=1'),
        api('/v1/conversations'),
        api('/v1/agents').catch(() => []),
        api('/v1/characters').catch(() => []),
      ]);
      const convs = c || [];
      setModels(m.data || m.models || m || []);
      setConversations(convs);
      setCurrent((curr) => (convs.some((x) => x.client_id === curr) ? curr : (convs[0]?.client_id || curr)));
      setAgents(asList(a, 'agents'));
      setCharacters(Array.isArray(ch) ? ch : []);
    } catch (e) { setError(e.message); }
  };
  useEffect(() => { refresh(); }, []);

  // keep the composer above the mobile keyboard
  useEffect(() => {
    const update = () => document.documentElement.style.setProperty('--ichat-vh', (window.visualViewport?.height || window.innerHeight) + 'px');
    update();
    window.visualViewport?.addEventListener('resize', update);
    window.addEventListener('resize', update);
    return () => {
      window.visualViewport?.removeEventListener('resize', update);
      window.removeEventListener('resize', update);
    };
  }, []);

  useEffect(() => {
    if (characters.length && roleplayId && !characters.some((c) => String(c.id) === roleplayId)) setRoleplayId('');
  }, [characters, roleplayId]);

  useEffect(() => { if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight; }, [messages, busy]);

  useEffect(() => {
    if (!sidebar) return undefined;
    const onKey = (e) => { if (e.key === 'Escape') setSidebar(false); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [sidebar]);

  const persist = async (next) => {
    try {
      await api('/v1/conversations/' + current, json('PUT', { name: conversationName(next, 'New conversation'), messages: next }));
      setConversations(await api('/v1/conversations'));
    } catch (e) { console.warn('conversation persistence', e); }
  };

  // Load the selected conversation; if a response is still generating server-side, re-attach to it.
  useEffect(() => {
    let alive = true;
    (async () => {
      setResumeAvailable(false);
      try {
        const c = await api('/v1/conversations/' + current);
        if (!alive) return;
        const base = c.messages || [];
        setMessages(base);
        const status = await api('/v1/conversations/' + current + '/live').catch(() => ({}));
        if (!alive) return;
        if (status.running) {
          setBusy(true);
          const response = await streamGet('/v1/conversations/' + current + '/live/stream');
          if (!response.body) throw new Error('Could not reconnect to the active response.');
          const state = createStreamState();
          const label = status.model || 'Recovered response';
          const snapshot = (textOverride) => [...base, { role: 'assistant', text: textOverride ?? state.answer, reasoning: state.reasoning, activity: [...state.activity], t: Date.now(), model: label }];
          await readSSE(response, (ev) => applyStreamEvent(state, ev), () => { if (alive) setMessages(snapshot()); });
          if (alive) {
            const final = snapshot(state.answer || status.reply || '(No response returned)');
            setMessages(final);
            await api('/v1/conversations/' + current, json('PUT', { name: conversationName(base, 'Conversation'), messages: final })).catch(() => {});
          }
        } else if (status.interrupted) {
          setResumeAvailable(true);
          setError('The previous response was interrupted before completion. You can retry the last message.');
        }
      } catch (e) {
        // A brand-new or deleted conversation has nothing saved yet: treat 404 as empty, not an error.
        if (alive && e.status === 404) setMessages([]);
        else if (alive) setError(e.message);
      } finally {
        if (alive) setBusy(false);
      }
    })();
    return () => { alive = false; };
  }, [current]);

  // ---- @mention suggestions
  const loadMentions = async (value) => {
    const match = value.match(/@(?:(agent|skill|tool)s?:)?([\w-]*)$/);
    if (!match) { setMentionOpen(false); return; }
    try {
      const [a, k, t] = await Promise.all([
        api('/v1/agents'),
        api('/v1/skills').catch(() => ({ skills: [] })),
        api('/admin/tools').catch(() => []),
      ]);
      const options = [
        ...asList(a, 'agents').filter((x) => x.enabled !== false).map((x) => ({ name: x.name, kind: 'agent' })),
        ...(k.skills || k || []).map((x) => ({ name: x.name, kind: 'skill' })),
        ...(Array.isArray(t) ? t : []).map((x) => ({ name: x.name, kind: 'tool' })),
      ];
      const kind = match[1]?.replace(/s$/, '');
      const needle = match[2].toLowerCase();
      setMentionOptions(options.filter((x) => (!kind || x.kind === kind) && x.name.toLowerCase().includes(needle)).slice(0, 8));
      setMentionOpen(true);
    } catch { setMentionOpen(false); }
  };
  const onText = (value) => { setText(value); loadMentions(value); };
  const pickMention = (replacer) => { setText(replacer); setMentionOpen(false); focusInput(); };

  // ---- conversation actions
  const newChat = () => {
    if (busy) return;
    setCurrent(newId()); setMessages([]); setError(''); setSidebar(false); focusInput();
  };
  const removeConversation = async (id) => {
    await api('/v1/conversations/' + id, { method: 'DELETE' });
    setConversations(await api('/v1/conversations'));
    if (current === id) newChat();
  };
  const selectConversation = (id) => { setCurrent(id); setSidebar(false); };

  const editMessage = (index) => {
    if (busy) return;
    const target = messages[index];
    if (!target || target.role !== 'user') return;
    setMessages(messages.slice(0, index)); setText(target.text || ''); setFiles([]); focusInput();
  };
  const regenerateMessage = (index) => {
    if (busy) return;
    let userIndex = messages[index]?.role === 'user' ? index : index - 1;
    while (userIndex >= 0 && messages[userIndex]?.role !== 'user') userIndex--;
    if (userIndex < 0) return;
    const history = messages.slice(0, userIndex);
    setMessages(history);
    send(messages[userIndex].text || '', history);
  };

  const speakMessage = (value) => {
    if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) { setError('Read aloud is not supported by this browser.'); return; }
    if (window.speechSynthesis.speaking) { window.speechSynthesis.cancel(); return; }
    window.speechSynthesis.speak(new SpeechSynthesisUtterance(value || ''));
  };
  const shareMessage = async (value) => {
    try {
      if (navigator.share) await navigator.share({ text: value });
      else { await navigator.clipboard.writeText(value); setError('Message copied to clipboard.'); }
    } catch (e) { if (e.name !== 'AbortError') setError('Could not share this message: ' + e.message); }
  };
  const shareConversation = async () => {
    if (!messages.length || sharing) return;
    setSharing(true); setError('');
    try {
      const items = messages.filter((m) => m.role === 'user' || m.role === 'assistant')
        .map((m) => ({ role: m.role, name: m.role === 'user' ? 'You' : 'iChat', text: m.text || '' }));
      const d = await api('/v1/share', json('POST', { title: conversations.find((c) => c.client_id === current)?.name || 'Shared conversation', messages: items }));
      const url = location.origin + d.url;
      try { await navigator.clipboard.writeText(url); } catch { /* clipboard blocked */ }
      window.open(url, '_blank', 'noopener');
      setError('Share link: ' + url);
    } catch (e) { setError('Share failed: ' + e.message); }
    finally { setSharing(false); }
  };
  const startVoice = () => {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) { setError('Voice input is not supported by this browser.'); return; }
    const rec = new SR();
    rec.lang = 'en-US'; rec.interimResults = true; rec.continuous = false;
    setVoiceListening(true);
    rec.onresult = (e) => setText(Array.from(e.results).map((x) => x[0]?.transcript || '').join(''));
    rec.onerror = (e) => setError('Microphone: ' + (e.error || 'recognition failed'));
    rec.onend = () => setVoiceListening(false);
    try { rec.start(); } catch (e) { setVoiceListening(false); setError(e.message); }
  };

  // ---- sending (chat, research, agent and group all share this path)
  const send = async (promptOverride = null, historyOverride = null) => {
    const prompt = promptOverride === null ? text.trim() : String(promptOverride || '').trim();
    const baseMessages = historyOverride || messages;
    if ((!prompt && !files.length) || busy) return;
    if (prompt.startsWith('/') && !files.length) {
      setText('');
      await runSlash(prompt, { messages, setMessages, persist, setError });
      return;
    }

    const { content, images } = await readAttachments(prompt, files);
    const next = [...baseMessages, { role: 'user', text: content, images, t: Date.now() }];
    setMessages(next); setText(''); setFiles([]); setBusy(true); setError('');
    const controller = new AbortController();
    abort.current = controller;

    try {
      const activeModel = resolveModel({ images, selectedModel, models, model });
      const roleplay = characters.find((c) => String(c.id) === roleplayId);
      const mentions = parseMentions(content, agents);
      const skillDefs = await api('/v1/skills').catch(() => ({ skills: [] }));
      const skillPrompt = buildSkillPrompt({ roleplay, mentions, skills: skillDefs.skills || [] });
      const wantsAutoAgent = !mentions.delegatedAgent && !agent && !groupMode && mode === 'chat' && content.trim().split(/\s+/).length >= 3;
      const agentConfig = agents.find((a) => String(a.id) === agent) || mentions.delegatedAgent || (wantsAutoAgent ? autoAgentForQuery(content, agents) : null);

      const { target, body } = buildRequest({
        mode, groupMode, groupAgents, multiMode, agentConfig, skillPrompt, content, prompt,
        routedContent: mentions.routedContent, next, model, activeModel, depth, conversationId: current,
      });
      const response = await stream(target, body, controller.signal);
      if (!response.ok || !response.body) throw new Error('Request failed (' + response.status + '): ' + (await response.text()).slice(0, 220));

      const state = createStreamState();
      const inputChars = next.reduce((n, m) => n + String(m.text || '').length, 0);
      const assistantBase = {
        role: 'assistant', t: Date.now(), liveInputChars: inputChars,
        model: models.find((m) => (m.id || m.name) === activeModel)?.name || activeModel,
      };
      const snapshot = (answerText) => [...next, {
        ...assistantBase, text: answerText, reasoning: state.reasoning,
        activity: [...state.activity], liveOutputChars: state.answer.length,
      }];
      setMessages(snapshot(''));
      await readSSE(response, (ev) => applyStreamEvent(state, ev), () => setMessages(snapshot(state.answer)));
      const final = snapshot(state.answer || '(No response returned)');
      setMessages(final);
      await persist(final);
    } catch (e) {
      if (e.name !== 'AbortError') {
        setError(e.message);
        setMessages([...next, { role: 'assistant', text: 'Request failed: ' + e.message, failed: true, t: Date.now() }]);
      }
    } finally {
      setBusy(false); abort.current = null; focusInput();
    }
  };

  const stop = () => {
    abort.current?.abort();
    api('/v1/conversations/' + current + '/live', { method: 'DELETE' }).catch(() => {});
  };

  const restoreLastMessage = () => {
    const last = [...messages].reverse().find((m) => m.role === 'user');
    if (last) { setText(last.text || ''); setResumeAvailable(false); setError(''); }
  };

  const messageActions = {
    onPrompt: (p) => { setText(p); focusInput(); },
    onEdit: editMessage, onRegenerate: regenerateMessage, onSpeak: speakMessage, onShare: shareMessage,
  };

  return (
    <div className="chat-workspace">
      <ChatSidebar
        open={sidebar} onClose={() => setSidebar(false)} conversations={visibleConversations}
        query={historyQuery} onQuery={setHistoryQuery} current={current}
        onSelect={selectConversation} onNew={newChat} onRemove={removeConversation}
      />
      <section className="chat-panel">
        <ChatToolbar
          sidebarOpen={sidebar} onToggleSidebar={() => setSidebar((v) => !v)}
          mode={mode} onMode={setMode} model={model} onModel={setModel} models={models}
          agent={agent} onAgent={setAgent} agents={agents} depth={depth} onDepth={setDepth}
          roleplayId={roleplayId} onRoleplay={(v) => { setRoleplayId(v); if (v) setGroupMode(false); }} characters={characters}
          groupMode={groupMode} onToggleGroup={() => { setGroupMode((v) => !v); setMode('chat'); }}
          onShare={shareConversation} canShare={messages.length > 0 && !sharing}
        />
        {groupMode && <GroupControls agents={agents} selected={groupAgents} onChange={setGroupAgents} strategy={multiMode} onStrategy={setMultiMode} />}
        <MessageList ref={scroll} messages={messages} busy={busy} actions={messageActions} />
        {resumeAvailable && (
          <div className="inline-error">Previous generation was interrupted.<button onClick={restoreLastMessage}>Restore last message to composer</button></div>
        )}
        {error && <div className="inline-error">{error}<button onClick={() => setError('')}>Dismiss</button></div>}
        <Composer
          inputRef={input} text={text} onText={onText} onSend={() => send()} onStop={stop} busy={busy}
          files={files} onAttach={(e) => setFiles((a) => [...a, ...Array.from(e.target.files || [])])}
          onRemoveFile={(i) => setFiles((a) => a.filter((_, j) => j !== i))}
          voiceListening={voiceListening} onVoice={startVoice}
          mentionOptions={mentionOptions} mentionOpen={mentionOpen} onPickMention={pickMention}
        />
      </section>
    </div>
  );
}
