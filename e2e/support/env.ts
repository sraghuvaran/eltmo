import fs from 'node:fs'
import path from 'node:path'

export const ROOT = path.resolve(__dirname, '..', '..')
export const AUTH_DIR = path.resolve(__dirname, '..', '.auth')

export const USERS = {
  admin: {
    username: process.env.E2E_ADMIN_USER || 'admin',
    password: process.env.E2E_ADMIN_PASSWORD || 'E2e-admin-pass-1',
  },
  developer: {
    username: process.env.E2E_DEVELOPER_USER || 'dev1',
    password: process.env.E2E_DEVELOPER_PASSWORD || 'E2e-developer-pass-1',
  },
  viewer: {
    username: process.env.E2E_VIEWER_USER || 'viewer1',
    password: process.env.E2E_VIEWER_PASSWORD || 'E2e-viewer-pass-1',
  },
} as const

export type Role = keyof typeof USERS

export const statePath = (role: Role) => path.join(AUTH_DIR, `${role}.json`)

export interface Meta {
  projectId: number
  projectName: string
  demoDir: string
}

export function meta(): Meta {
  return JSON.parse(fs.readFileSync(path.join(AUTH_DIR, 'meta.json'), 'utf8'))
}
