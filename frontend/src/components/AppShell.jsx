import React,{useState} from 'react';
import {NavLink,Outlet,useLocation} from 'react-router-dom';
import {Bot,MessageSquare,Search,Globe2,Library,Brain,Blocks,Plug,KeyRound,Settings,UserRound,Wallet,Workflow,PanelLeft,LogOut,Command,BookOpen,ChevronRight,Menu,X} from 'lucide-react';
import {useAuth} from '../lib/AuthProvider';
const groups=[
 {label:'Workspace',items:[['/chat','Chat',MessageSquare],['/research','Research',Search],['/roleplay','Worlds',Globe2],['/roleplay/scene','Story rooms',BookOpen],['/agents','Agents',Bot],['/skills','Skills',Workflow]]},
 {label:'Knowledge',items:[['/library','Library',Library],['/memory','Memory',Brain],['/artifacts','Artifacts',Blocks],['/connectors','Connectors',Plug]]},
 {label:'Account',items:[['/profile','Profile',UserRound],['/pay','Billing',Wallet],['/settings','Settings',Settings]]},
 {label:'Administration',items:[['/dashboard','Dashboard',Command],['/keys','API keys',KeyRound]]}
];
export default function AppShell(){
 const {user,logout}=useAuth();const loc=useLocation();const [navOpen,setNavOpen]=useState(false);
 const title=groups.flatMap(g=>g.items).find(([p])=>loc.pathname===p)?.[1]||'iChat';
 const isChat=loc.pathname==='/chat';return <div className={'app-shell '+(isChat?'chat-shell':'') }>
  {navOpen&&<button className="mobile-nav-backdrop" aria-label="Close navigation" onClick={()=>setNavOpen(false)}/>}<aside className={'app-sidebar '+(navOpen?'mobile-open':'')}>
   <NavLink to="/chat" className="brand"><img src="/static/img/ichat-mark-v4-192.png"/><span>iChat<small>AI workspace</small></span></NavLink>
   <div className="nav-scroll">{groups.filter(g=>g.label!=='Administration'||!user||user.role==='admin').map(g=><section className="nav-group" key={g.label}><div className="nav-label">{g.label}</div>{g.items.map(([to,label,Icon])=><NavLink key={to} to={to} end onClick={()=>setNavOpen(false)} className={({isActive})=>'nav-item'+(isActive?' active':'')}><Icon size={17}/><span>{label}</span><ChevronRight size={13}/></NavLink>)}</section>)}</div>
   <div className="account-row"><div className="avatar">{(user?.display_name||user?.username||'A')[0].toUpperCase()}</div><div className="account-name"><b>{user?.display_name||user?.username||'Account'}</b><small>{user?.plan||'Personal workspace'}</small></div><button className="icon-btn" onClick={logout} title="Sign out"><LogOut size={16}/></button></div>
  </aside>
  <main className={'app-main '+(isChat?'chat-main':'')}><header className="app-header"><button className="mobile-menu-button" onClick={()=>setNavOpen(!navOpen)} aria-label="Toggle navigation">{navOpen?<X size={18}/>:<Menu size={18}/>}</button><div className="mobile-brand"><img src="/static/img/ichat-mark-v4-192.png"/> iChat</div><div className="page-heading">{title}</div><div className="header-actions"><span className="online-dot"/> All systems ready</div></header><div className={'page-content '+(isChat?'chat-page-content':'')}><Outlet/></div></main>
 </div>
}
