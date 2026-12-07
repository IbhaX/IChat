import React,{createContext,useContext,useEffect,useState} from 'react';
import {api,token} from './api';
const AuthContext=createContext({user:null,loading:true,logout:()=>{}});
export const useAuth=()=>useContext(AuthContext);
export function AuthProvider({children}) {
 const [user,setUser]=useState(()=>{try{return JSON.parse(localStorage.getItem('nova_user')||'null')}catch{return null}});
 const [loading,setLoading]=useState(true);
 useEffect(()=>{let alive=true;if(location.pathname==='/'||location.pathname.startsWith('/share/')){setLoading(false);return()=>{alive=false}};(async()=>{try{
   if(!token()){const s=await fetch('/v1/auth/sso',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}).then(r=>r.ok?r.json():null);if(s?.token){localStorage.setItem('nova_user_token',s.token);localStorage.setItem('nova_user',JSON.stringify(s.user||{}));setUser(s.user||null)}}
   const me=await api('/v1/auth/me');if(!alive)return;
   if(me?.user){setUser(me.user);localStorage.setItem('nova_user',JSON.stringify(me.user))}
   else if(me?.auth_required&&!token()){location.assign('/login?next='+encodeURIComponent(location.pathname+location.search));return}
 }catch(e){console.warn('Auth bootstrap:',e)}finally{if(alive)setLoading(false)}})();return()=>{alive=false}},[]);
 const logout=async()=>{try{await api('/v1/auth/logout',{method:'POST'})}catch{}localStorage.removeItem('nova_user_token');localStorage.removeItem('nova_user');location.assign('https://iauth.ibhax.com/sso/logout?return='+encodeURIComponent('https://ibhax.com/'))};
 return <AuthContext.Provider value={{user,loading,logout}}>{loading ? <div className="auth-splash"><img src="/static/img/ichat-mark-v4-192.png"/><span>Loading iChat workspace…</span></div> : children}</AuthContext.Provider>;
}
