import React from 'react';
import { ChevronDown, PanelLeft, Share2, Users } from 'lucide-react';

const MODES = [['chat', 'Chat'], ['research', 'Research']];

export default function ChatToolbar({
  sidebarOpen, onToggleSidebar, mode, onMode, model, onModel, models, agent, onAgent, agents,
  depth, onDepth, roleplayId, onRoleplay, characters, groupMode, onToggleGroup, onShare, canShare,
}) {
  return (
    <div className="chat-toolbar">
      <button className="icon-btn mobile-only" aria-label="Toggle conversations" aria-expanded={sidebarOpen} aria-controls="chat-history" onClick={onToggleSidebar}><PanelLeft size={18} /></button>
      <div className="mode-switch">
        {MODES.map(([v, l]) => <button key={v} className={mode === v ? 'selected' : ''} onClick={() => onMode(v)}>{l}</button>)}
      </div>
      <div className="model-select">
        <select value={model} onChange={(e) => onModel(e.target.value)}>
          <option value="auto">Auto · Best available</option>
          {models.map((m) => <option key={m.id || m.name} value={m.id || m.name}>{m.name || m.id}</option>)}
        </select>
        <ChevronDown size={14} />
      </div>
      <div className="model-select agent-select">
        <select value={agent} onChange={(e) => onAgent(e.target.value)}>
          <option value="">Default assistant</option>
          {agents.map((a) => <option key={a.id} value={a.id}>Agent · {a.name}</option>)}
        </select>
      </div>
      <div className="model-select depth-select">
        <select value={depth} onChange={(e) => onDepth(e.target.value)}>
          <option value="quick">Quick</option>
          <option value="standard">Standard</option>
          <option value="deep">Deep</option>
        </select>
      </div>
      <div className="model-select roleplay-select">
        <select aria-label="Roleplay character" value={roleplayId} onChange={(e) => onRoleplay(e.target.value)}>
          <option value="">Roleplay · Off</option>
          {characters.map((c) => <option key={c.id} value={c.id}>{c.emoji || '🎭'} {c.name}</option>)}
        </select>
      </div>
      <button className={'icon-btn ' + (groupMode ? 'selected' : '')} title="Multi-agent group" onClick={onToggleGroup}><Users size={16} /></button>
      <button className="icon-btn" title="Share conversation" onClick={onShare} disabled={!canShare}><Share2 size={16} /></button>
    </div>
  );
}
