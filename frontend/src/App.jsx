import React,{lazy,Suspense} from 'react';
import {BrowserRouter,Routes,Route} from 'react-router-dom';
import {AuthProvider} from './lib/AuthProvider';
import AppShell from './components/AppShell';
const ChatPage=lazy(()=>import('./pages/ChatPage'));
const DashboardPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.DashboardPage})));
const KeysPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.KeysPage})));
const AgentsPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.AgentsPage})));
const SkillsPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.SkillsPage})));
const LibraryPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.LibraryPage})));
const MemoryPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.MemoryPage})));
const ArtifactsPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.ArtifactsPage})));
const ConnectorsPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.ConnectorsPage})));
const ResearchPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.ResearchPage})));
const WorldsPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.WorldsPage})));
const RoleplayPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.RoleplayPage})));
const ProfilePage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.ProfilePage})));
const SettingsPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.SettingsPage})));
const BillingPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.BillingPage})));
const TextbookPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.TextbookPage})));
const SharePage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.SharePage})));
const LoginPage=lazy(()=>import('./pages/WorkspacePages').then(m=>({default:m.LoginPage})));
function PageLoader(){return <div className="auth-splash"><img src="/static/img/ichat-mark-v4-192.png"/><span>Loading page…</span></div>}
function Landing(){return <div className="landing-screen"><div className="landing-nav"><a className="brand" href="/"><img src="/static/img/ichat-mark-v4-192.png"/>iChat</a><a className="btn secondary" href="/login">Sign in</a></div><div className="landing-hero"><div className="eyebrow">ONE AI WORKSPACE</div><h1>Every model.<br/><span>One workspace.</span></h1><p>Bring models, agents, research, memory and your knowledge together in one focused workspace.</p><div className="landing-actions"><a className="btn primary" href="/chat">Open iChat</a><a className="btn secondary" href="/research">Explore research</a></div><div className="landing-orbit"><img src="/static/img/ichat-mark-v4-192.png"/></div></div><div className="landing-features">{[['Chat','Talk to the models you choose.'],['Agents','Delegate work to specialist agents.'],['Research','Create structured, source-backed reports.'],['Memory','Keep useful context close at hand.']].map(([t,d])=><div className="feature-card" key={t}><h3>{t}</h3><p>{d}</p></div>)}</div></div>}
function NotFound(){return <div className="login-screen"><div><div className="eyebrow">404 · NOT FOUND</div><h1>That page isn't here.</h1><p className="muted">The link may be outdated or the page may have moved.</p><a className="btn primary" href="/chat">Back to iChat</a></div></div>}
function RoutedApp(){return <AuthProvider><Suspense fallback={<PageLoader/>}><Routes>
<Route path="/" element={<Landing/>}/><Route path="/login" element={<LoginPage/>}/>
<Route element={<AppShell/>}>
<Route path="/chat" element={<ChatPage/>}/><Route path="/dashboard" element={<DashboardPage/>}/><Route path="/keys" element={<KeysPage/>}/><Route path="/settings" element={<SettingsPage/>}/><Route path="/profile" element={<ProfilePage/>}/><Route path="/research" element={<ResearchPage/>}/><Route path="/roleplay" element={<WorldsPage/>}/><Route path="/roleplay/scene" element={<RoleplayPage/>}/><Route path="/agents" element={<AgentsPage/>}/><Route path="/skills" element={<SkillsPage/>}/><Route path="/library" element={<LibraryPage/>}/><Route path="/memory" element={<MemoryPage/>}/><Route path="/artifacts" element={<ArtifactsPage/>}/><Route path="/connectors" element={<ConnectorsPage/>}/><Route path="/pay" element={<BillingPage/>}/><Route path="/textbook/:run_id" element={<TextbookPage/>}/><Route path="/share/:share_id" element={<SharePage/>}/>
</Route><Route path="*" element={<NotFound/>}/></Routes></Suspense></AuthProvider>}
export default function App(){return <BrowserRouter><RoutedApp/></BrowserRouter>}
