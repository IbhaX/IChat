import React from 'react';
import { Mic, Paperclip, Send, Square } from 'lucide-react';

const MENTION_TAIL = /@(?:(?:agent|skill|tool):)?[\w-]*$/i;

export default function Composer({
  inputRef, text, onText, onSend, onStop, busy, files, onAttach, onRemoveFile,
  voiceListening, onVoice, mentionOptions, mentionOpen, onPickMention,
}) {
  return (
    <div className="composer">
      <div className="attachment-list">
        {files.map((f, i) => <span key={i}>{f.name}<button onClick={() => onRemoveFile(i)}>×</button></span>)}
      </div>
      <div className="composer-input-wrap">
        <textarea
          ref={inputRef} value={text} rows={2} placeholder="Message iChat…"
          onChange={(e) => onText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); onSend(); } }}
        />
        {mentionOpen && mentionOptions.length > 0 && (
          <div className="mention-suggestions">
            {mentionOptions.map((m) => (
              <button key={m.kind + m.name} onClick={() => onPickMention((v) => v.replace(MENTION_TAIL, '@' + m.kind + ':' + m.name + ' '))}>
                <b>@{m.name}</b><small>{m.kind}</small>
              </button>
            ))}
          </div>
        )}
        <div className="composer-actions">
          <button type="button" className={'icon-btn ' + (voiceListening ? 'voice-active' : '')} title="Voice input" onClick={onVoice}><Mic size={17} /></button>
          <label className="icon-btn" title="Attach files"><Paperclip size={17} /><input type="file" multiple hidden onChange={onAttach} /></label>
          <span className="composer-hint">Enter to send · Shift + Enter for newline</span>
          {busy
            ? <button className="send-button stop" onClick={onStop}><Square size={16} /></button>
            : <button className="send-button" onClick={() => onSend()} disabled={!text.trim() && !files.length}><Send size={17} /></button>}
        </div>
      </div>
    </div>
  );
}
