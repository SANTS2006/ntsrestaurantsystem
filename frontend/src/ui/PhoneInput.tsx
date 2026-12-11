import { useEffect, useMemo, useState, type InputHTMLAttributes } from 'react'

type Country = { iso: string; name: string; dial: string }
/** Sierra Leone first (the default); the list covers West Africa, the rest of Africa and the main places customers call from. */
export const COUNTRIES: Country[] = [
  { iso: 'SL', name: 'Sierra Leone', dial: '232' }, { iso: 'LR', name: 'Liberia', dial: '231' }, { iso: 'GN', name: 'Guinea', dial: '224' }, { iso: 'GH', name: 'Ghana', dial: '233' },
  { iso: 'NG', name: 'Nigeria', dial: '234' }, { iso: 'SN', name: 'Senegal', dial: '221' }, { iso: 'GM', name: 'Gambia', dial: '220' }, { iso: 'CI', name: 'Côte d’Ivoire', dial: '225' },
  { iso: 'ML', name: 'Mali', dial: '223' }, { iso: 'TG', name: 'Togo', dial: '228' }, { iso: 'KE', name: 'Kenya', dial: '254' }, { iso: 'UG', name: 'Uganda', dial: '256' },
  { iso: 'TZ', name: 'Tanzania', dial: '255' }, { iso: 'ZA', name: 'South Africa', dial: '27' }, { iso: 'GB', name: 'United Kingdom', dial: '44' }, { iso: 'US', name: 'United States / Canada', dial: '1' },
  { iso: 'FR', name: 'France', dial: '33' }, { iso: 'DE', name: 'Germany', dial: '49' }, { iso: 'IN', name: 'India', dial: '91' }, { iso: 'CN', name: 'China', dial: '86' },
  { iso: 'AE', name: 'United Arab Emirates', dial: '971' }, { iso: 'LB', name: 'Lebanon', dial: '961' },
]
const flag = (iso: string) => String.fromCodePoint(...[...iso].map((c) => 127397 + c.charCodeAt(0)))
const DEFAULT = COUNTRIES[0]

/** Splits "+23276123456" into its country and the number without the country code. A number with no "+" is a local number of the default country. */
export function splitPhone(value: string): { country: Country; national: string } {
  const v = value.replace(/[^\d+]/g, '')
  if (!v.startsWith('+')) return { country: DEFAULT, national: v.replace(/^0+/, '') }
  const digits = v.slice(1)
  const match = [...COUNTRIES].sort((a, b) => b.dial.length - a.dial.length).find((c) => digits.startsWith(c.dial))
  return match ? { country: match, national: digits.slice(match.dial.length) } : { country: DEFAULT, national: digits }
}

type Props = Omit<InputHTMLAttributes<HTMLInputElement>, 'value' | 'onChange' | 'type'> & { value: string; onChange: (e: { target: { value: string } }) => void }

/** A country code picker plus the number. It always reports the full international number (E.164, for example +23276123456), or '' when empty. */
export default function PhoneInput({ value, onChange, className = 'input', placeholder, ...rest }: Props) {
  const init = useMemo(() => splitPhone(value), []) // eslint-disable-line react-hooks/exhaustive-deps
  const [country, setCountry] = useState(init.country)
  const [national, setNational] = useState(init.national)
  useEffect(() => { // the form was reset or filled from outside
    const s = splitPhone(value)
    if (value === '' ? national !== '' : s.country.dial + s.national !== country.dial + national) { setCountry(s.country); setNational(s.national) }
  }, [value]) // eslint-disable-line react-hooks/exhaustive-deps
  const emit = (c: Country, n: string) => onChange({ target: { value: n ? `+${c.dial}${n}` : '' } })
  return (
    <div className="phone-input">
      <select aria-label="Country code" className={className} value={country.iso} onChange={(e) => { const c = COUNTRIES.find((x) => x.iso === e.target.value) ?? DEFAULT; setCountry(c); emit(c, national) }}>
        {COUNTRIES.map((c) => <option key={c.iso} value={c.iso}>{flag(c.iso)} {c.name} (+{c.dial})</option>)}
      </select>
      <input {...rest} className={className} type="tel" inputMode="tel" autoComplete={rest.autoComplete ?? 'tel-national'} placeholder={placeholder ?? 'Enter the phone number'} value={national}
        onChange={(e) => { const n = e.target.value.replace(/\D/g, '').replace(/^0+/, ''); setNational(n); emit(country, n) }} />
    </div>
  )
}
