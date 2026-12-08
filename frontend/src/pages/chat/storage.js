import {useEffect,useState} from 'react';

// useState mirrored to localStorage. serialize() may return null/'' to remove the key.
export function usePersistedState(key, { initial, parse = (v) => v, serialize = (v) => String(v) }) {
  const [value, setValue] = useState(() => {
    try {
      const raw = localStorage.getItem(key);
      if (raw !== null) return parse(raw);
    } catch { /* fall through to initial */ }
    return typeof initial === 'function' ? initial() : initial;
  });
  useEffect(() => {
    try {
      const out = serialize(value);
      if (out === null || out === '') localStorage.removeItem(key);
      else localStorage.setItem(key, out);
    } catch { /* storage unavailable */ }
  }, [key, value]); // eslint-disable-line react-hooks/exhaustive-deps
  return [value, setValue];
}
