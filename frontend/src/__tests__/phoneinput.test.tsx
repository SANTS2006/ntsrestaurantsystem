import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it } from 'vitest'
import PhoneInput, { splitPhone } from '../ui/PhoneInput'

function Host({ start = '' }: { start?: string }) {
  const [v, setV] = useState(start)
  return <><PhoneInput value={v} onChange={(e) => setV(e.target.value)} /><output>{v}</output></>
}

describe('PhoneInput', () => {
  it('defaults to Sierra Leone and reports the international number', () => {
    render(<Host />)
    fireEvent.change(screen.getByPlaceholderText('Enter the phone number'), { target: { value: '076 123 456' } })
    expect(screen.getByRole('status').textContent).toBe('+23276123456')
  })
  it('changes the country code and reads an existing number back', () => {
    render(<Host start="+23276123456" />)
    expect((screen.getByPlaceholderText('Enter the phone number') as HTMLInputElement).value).toBe('76123456')
    fireEvent.change(screen.getByLabelText('Country code'), { target: { value: 'GH' } })
    expect(screen.getByRole('status').textContent).toBe('+23376123456')
  })
  it('splits numbers by the longest matching country code', () => {
    expect(splitPhone('+447700900123').country.iso).toBe('GB')
    expect(splitPhone('+12025550123').country.iso).toBe('US')
    expect(splitPhone('076123456')).toMatchObject({ national: '76123456' })
  })
})
