const API_BASE = localStorage.getItem('gateway_url') || '';
export const token = () => localStorage.getItem('nova_user_token') || '';
export async function api(path, options = {}) {
  const authReady = window.NovaAuthReady;
  if (authReady) await Promise.resolve(authReady).catch(() => {});
  const headers = new Headers(options.headers || {});
  headers.set('X-User-Token', token());
  if (options.body && !(options.body instanceof FormData) && !headers.has('Content-Type')) headers.set('Content-Type','application/json');
  const response = await fetch(API_BASE + path, {...options, headers});
  if (response.status === 204) return null;
  const type = response.headers.get('content-type') || '';
  const data = type.includes('application/json') ? await response.json().catch(()=>({})) : await response.text();
  if (response.status === 401) {
    const detail = data?.detail?.error?.type || data?.detail;
    if (detail === 'authentication_required' || detail === 'Authentication required') {
      localStorage.removeItem('nova_user_token'); localStorage.removeItem('nova_user');
      location.assign('/login?next='+encodeURIComponent(location.pathname+location.search));
    }
  }
  if (!response.ok) throw Object.assign(new Error(data?.detail?.error?.message || data?.detail || data?.error?.message || ('HTTP '+response.status)), {status:response.status, body:data});
  return data;
}
export async function adminApi(path, options={}) {
  const headers = new Headers(options.headers || {});
  headers.set('X-Admin-Token', sessionStorage.getItem('admin_token') || '');
  return api(path,{...options,headers});
}
export const json = (method, body) => ({method, body:JSON.stringify(body)});
export async function stream(path, body, signal) {
  const headers = new Headers({'X-User-Token':token(),'Content-Type':'application/json'});
  return fetch(API_BASE+path,{method:'POST',headers,body:JSON.stringify(body),signal});
}

export async function streamGet(path, signal) {
  const authReady = window.NovaAuthReady;
  if (authReady) await Promise.resolve(authReady).catch(() => {});
  const headers = new Headers({'X-User-Token':token()});
  return fetch(API_BASE+path,{method:'GET',headers,signal});
}
