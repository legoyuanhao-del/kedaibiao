import { get } from './client.js'

export function health() {
  return get('/api/health')
}

export function dashboard() {
  return get('/dashboard')
}
