import React from 'react';
import { ChevronDown, Copy, Mic, MoreHorizontal, RefreshCw, Share2 } from 'lucide-react';
import ResponseContent from '../../components/ResponseContent';
import ActivityPanel from '../../components/ActivityPanel';

const STARTERS = [
  'Explain a difficult concept with examples',
  'Build a Python API step by step',
  'Research a topic with reliable sources',
  'Review my code and find bugs',
];

function Welcome({ onPrompt }) {
  return (
    <div className="chat-welcome">
      <div className="welcome-mark"><img src="/static/img/ichat-mark-v4-192.png" alt="" /></div>
      <h1>What can I help you with?</h1>
      <p>One workspace for models, agents, research and ideas.</p>
      <div className="prompt-grid">
        {STARTERS.map((p, i) => (
          <button key={p} onClick={() => onPrompt(p)}>
            <span className="prompt-card-index">0{i + 1}</span><span>{p}</span><ChevronDown size={14} />
          </button>
        ))}
      </div>
    </div>
  );
}

function Message({ m, index, isLast, busy, actions }) {
  const { onPrompt, onEdit, onRegenerate, onSpeak, onShare } = actions;
  return (
    <article className={'message ' + m.role}>
      <div className="message-role">{m.role === 'user' ? 'You' : (m.agentName || 'iChat')}{m.model && <small>{m.model}</small>}</div>
      <div className="message-body markdown-content">
        {m.role === 'assistant'
          ? <><ResponseContent text={m.text || ''} onPrompt={onPrompt} />{busy && isLast && <span className="live-caret" aria-label="Generating" />}</>
          : <>{m.text || ''}{m.images?.map((src, j) => <img className="chat-attachment-image" key={j} src={src} alt="Uploaded attachment" />)}</>}
      </div>
      {m.role === 'assistant' && <ActivityPanel events={m.activity || []} busy={busy && isLast} inputChars={m.liveInputChars || 0} outputChars={m.liveOutputChars || 0} model={m.model || ''} />}
      {m.reasoning && <details><summary>Reasoning</summary><pre>{m.reasoning}</pre></details>}
      <div className="message-actions">
        <button onClick={() => navigator.clipboard.writeText(m.text || '')}><Copy size={14} /> Copy</button>
        {m.role === 'user'
          ? <button disabled={busy} onClick={() => onEdit(index)}><MoreHorizontal size={14} /> Edit & resend</button>
          : <>
              <button disabled={busy} onClick={() => onRegenerate(index)}><RefreshCw size={14} /> Regenerate</button>
              <button onClick={() => onSpeak(m.text)}><Mic size={14} /> Read aloud</button>
              <button onClick={() => onShare(m.text || '')}><Share2 size={14} /> Share</button>
            </>}
      </div>
    </article>
  );
}

const MessageList = React.forwardRef(function MessageList({ messages, busy, actions }, ref) {
  return (
    <div className="message-scroll" ref={ref}>
      {messages.length === 0
        ? <Welcome onPrompt={actions.onPrompt} />
        : <div className="messages">{messages.map((m, i) => <Message key={i} m={m} index={i} isLast={i === messages.length - 1} busy={busy} actions={actions} />)}</div>}
    </div>
  );
});
export default MessageList;
