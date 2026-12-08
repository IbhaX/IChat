import React from 'react';

const STRATEGIES = [
  ['parallel', 'Parallel · synthesize answers'],
  ['pipeline', 'Pipeline · ordered stages'],
  ['debate', 'Debate · rebuttal and verdict'],
  ['roundtable', 'Roundtable · moderated discussion'],
  ['brainstorm', 'Brainstorm · rank ideas'],
];
const MAX_GROUP = 6;

export default function GroupControls({ agents, selected, onChange, strategy, onStrategy }) {
  const toggle = (id) => onChange((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : prev.length < MAX_GROUP ? [...prev, id] : prev));
  const move = (id, by) => (e) => {
    e.preventDefault(); e.stopPropagation();
    onChange((list) => {
      const n = [...list], i = n.indexOf(id), j = i + by;
      if (j < 0 || j >= n.length) return list;
      [n[i], n[j]] = [n[j], n[i]];
      return n;
    });
  };
  return (
    <div className="group-controls">
      <div className="group-controls-head"><b>Multi-agent group</b><span>{selected.length} selected</span></div>
      <div className="group-agent-list">
        {agents.filter((a) => a.enabled !== false).map((a) => {
          const pos = selected.indexOf(a.id);
          return (
            <label key={a.id}>
              <input type="checkbox" checked={pos >= 0} onChange={() => toggle(a.id)} />
              <span>{pos >= 0 ? pos + 1 + '. ' : ''}{a.name}</span>
              {pos >= 0 && <>
                <button type="button" title="Move earlier" disabled={pos === 0} onClick={move(a.id, -1)}>↑</button>
                <button type="button" title="Move later" disabled={pos === selected.length - 1} onClick={move(a.id, 1)}>↓</button>
              </>}
            </label>
          );
        })}
      </div>
      <select value={strategy} onChange={(e) => onStrategy(e.target.value)}>
        {STRATEGIES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </div>
  );
}
