import { Archive, PauseCircle } from 'lucide-react'

/**
 * What visitors see when the platform has suspended or removed a restaurant. Deliberately neutral: no restaurant name, colours, picture
 * or reason, because nothing about the restaurant is loaded and nothing private should be shown.
 */
export default function Unavailable({ kind }: { kind: 'suspended' | 'deleted' }) {
  const gone = kind === 'deleted'
  return (
    <main className={`unavail ${gone ? 'gone' : 'paused'}`}>
      <div className="unavail-card">
        <span className="unavail-icon" aria-hidden>{gone ? <Archive size={44} /> : <PauseCircle size={44} />}</span>
        <h1>{gone ? 'This Restaurant Website Is No Longer Available' : 'This Restaurant Is Temporarily Unavailable'}</h1>
        <p>{gone
          ? 'The website or service you are trying to access is no longer available. Please contact the business directly if you need further assistance.'
          : 'We’re sorry, but this restaurant’s online system is currently unavailable. Please contact the business administrator for further information.'}</p>
        <a className="btn secondary" href="/">Visit the main website</a>
      </div>
    </main>
  )
}
