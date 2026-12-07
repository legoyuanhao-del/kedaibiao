import { readFileSync } from 'node:fs'
const settings = readFileSync(new URL('../../../extension/settings.js', import.meta.url), 'utf8')
// Execute the same prerequisite as manifest content scripts and the worker's importScripts.
export const withSettings = source => settings + '\n' + source.replace(/^importScripts\("settings.js"\);\n/, '')
