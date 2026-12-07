import React from 'react';
export function PageTitle({title,description,actions}){return <div className="page-title"><div><h1>{title}</h1>{description&&<p>{description}</p>}</div>{actions&&<div className="title-actions">{actions}</div>}</div>}
export function Card({title,description,actions,children,className=''}){return <section className={'panel '+className}><div className="panel-head">{title&&<div><h2>{title}</h2>{description&&<p>{description}</p>}</div>}{actions}</div>{children}</section>}
export function Empty({title='Nothing here yet',description='Items will appear here when available.'}){return <div className="empty-state"><div className="empty-icon">✦</div><b>{title}</b><p>{description}</p></div>}
export function ErrorState({error,onRetry}){return <div className="error-state"><b>Could not load this section</b><p>{String(error?.message||error)}</p>{onRetry&&<button className="btn" onClick={onRetry}>Try again</button>}</div>}
export function Loading(){return <div className="loading-state"><span className="spinner"/> Loading…</div>}
export function Button({children,variant='primary',...props}){return <button className={'btn '+variant} {...props}>{children}</button>}
