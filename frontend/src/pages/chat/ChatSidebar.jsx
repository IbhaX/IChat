import React from 'react';
import { MessageSquare, Trash2, X } from 'lucide-react';

export default function ChatSidebar({ open, onClose, conversations, query, onQuery, current, onSelect, onNew, onRemove }) {
  return (
    <>
      {open && <button className="chat-history-backdrop" aria-label="Close conversations" onClick={onClose} />}
      <aside id="chat-history" aria-label="Conversations" className={'chat-history ' + (open ? 'show' : '')}>
        <div className="history-top">
          <b>Conversations</b>
          <div className="history-actions">
            <button className="btn small" onClick={onNew}>＋ New</button>
            <button className="icon-btn history-close" aria-label="Close conversations" onClick={onClose}><X size={19} /></button>
          </div>
        </div>
        <input className="field" placeholder="Search conversations…" value={query} onChange={(e) => onQuery(e.target.value)} />
        {conversations.map((c) => (
          <div className={'history-item ' + (c.client_id === current ? 'active' : '')} key={c.client_id}>
            <button onClick={() => onSelect(c.client_id)}><MessageSquare size={15} /><span>{c.name || 'Untitled conversation'}</span></button>
            <button className="icon-btn" onClick={() => onRemove(c.client_id)}><Trash2 size={14} /></button>
          </div>
        ))}
      </aside>
    </>
  );
}
