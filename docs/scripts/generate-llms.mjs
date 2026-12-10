#!/usr/bin/env node
// Generates llms.txt (index) and llms-full.txt (every page as markdown) from docs/pages, following
// https://llmstxt.org. Runs before `next build` / `next dev` (see package.json), so the files never drift from the
// pages, and from `make docs-llms`, which also refreshes the copy bundled with the django_superapp CLI.
//
//   node scripts/generate-llms.mjs [--out DIR ...] [--site-url URL]
//
// --out defaults to docs/public (served at the site root). --site-url defaults to $DOCS_SITE_URL or the live site.
// No dependencies: Node's standard library only.

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const DOCS_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const PAGES_DIR = path.join(DOCS_DIR, 'pages')
const DEFAULT_SITE_URL = 'https://django-superapp.bringes.io'

const TITLE = 'Django SuperApp'
const SUMMARY =
  'django-superapp builds Django projects out of standalone apps. Every feature lives in its own app under ' +
  '`superapp/apps/<app>/`, which plugs itself into the project through its own `settings.py` and `urls.py` hooks. ' +
  'Projects and shared apps (admin portal, authentication, Celery tasks, ...) are created from copier templates with ' +
  'the `django_superapp` CLI and updated from those templates later.'
const DETAILS =
  'Pages are listed in reading order. `llms-full.txt` contains every page as markdown. In a project, ' +
  '`django_superapp docs` downloads these pages into `.superapp/docs/`, with this index linking the local files.'

function parseArgs(argv) {
  const args = { out: [], siteUrl: process.env.DOCS_SITE_URL || DEFAULT_SITE_URL }
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--out') args.out.push(path.resolve(argv[++i]))
    else if (argv[i] === '--site-url') args.siteUrl = argv[++i]
    else throw new Error(`Unknown argument: ${argv[i]}`)
  }
  if (!args.out.length) args.out.push(path.join(DOCS_DIR, 'public'))
  args.siteUrl = args.siteUrl.replace(/\/+$/, '')
  return args
}

function readMeta(dir) {
  const file = path.join(dir, '_meta.json')
  return fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {}
}

function metaTitle(value, fallback) {
  if (typeof value === 'string') return value
  if (value && typeof value.title === 'string') return value.title
  return fallback
}

function isHidden(key, value) {
  return key === '404' || key.startsWith('_') || key === 'api' || (value && value.display === 'hidden')
}

// Keys in _meta.json order first, then entries Nextra would still show (files and folders not listed), sorted.
function orderedEntries(dir) {
  const meta = readMeta(dir)
  const keys = Object.keys(meta)
  const extra = fs
    .readdirSync(dir)
    .map(name => name.replace(/\.mdx?$/, ''))
    .filter(name => !keys.includes(name) && !name.startsWith('_') && !name.startsWith('.'))
    .sort()
  return [...keys, ...new Set(extra)].map(key => [key, meta[key]])
}

function pageFile(dir, key) {
  for (const ext of ['.mdx', '.md']) {
    const file = path.join(dir, key + ext)
    if (fs.existsSync(file)) return file
  }
  return null
}

// Walks the page tree in sidebar order and returns sections of pages.
function collectSections() {
  const sections = []
  let current = { title: 'Overview', pages: [] }
  const optional = []

  const addPages = (dir, routePrefix, titlePrefix) => {
    for (const [key, value] of orderedEntries(dir)) {
      if (isHidden(key, value)) continue
      if (value && value.type === 'separator') continue
      if (value && value.href) continue
      const file = pageFile(dir, key)
      const subdir = path.join(dir, key)
      const title = metaTitle(value, key)
      if (file) {
        const route = key === 'index' ? routePrefix || '/' : `${routePrefix}/${key}`
        current.pages.push({ file, route, title: titlePrefix ? `${titlePrefix}: ${title}` : title })
      } else if (fs.existsSync(subdir) && fs.statSync(subdir).isDirectory()) {
        addPages(subdir, `${routePrefix}/${key}`, titlePrefix ? `${titlePrefix}: ${title}` : title)
      }
    }
  }

  for (const [key, value] of orderedEntries(PAGES_DIR)) {
    if (isHidden(key, value)) continue
    if (value && value.type === 'separator') {
      if (current.pages.length) sections.push(current)
      current = { title: value.title || key.replace(/^-+\s*/, ''), pages: [] }
    } else if (value && value.href) {
      optional.push({ title: metaTitle(value, key).replace(/\s*↗\s*$/, ''), url: value.href })
    } else {
      const file = pageFile(PAGES_DIR, key)
      if (file) {
        current.pages.push({ file, route: key === 'index' ? '/' : `/${key}`, title: metaTitle(value, key) })
      } else if (fs.existsSync(path.join(PAGES_DIR, key))) {
        addPages(path.join(PAGES_DIR, key), `/${key}`, metaTitle(value, key))
      }
    }
  }
  if (current.pages.length) sections.push(current)
  return { sections, optional }
}

function splitFrontMatter(source) {
  const match = source.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n?/)
  if (!match) return { data: {}, body: source }
  const data = {}
  for (const line of match[1].split(/\r?\n/)) {
    const kv = line.match(/^([A-Za-z_][\w-]*):\s*(.*)$/)
    if (kv) data[kv[1]] = kv[2].replace(/^(['"])(.*)\1$/, '$2').trim()
  }
  return { data, body: source.slice(match[0].length) }
}

function absolutize(text, siteUrl) {
  // Markdown links and images pointing at the site itself: ](/path) -> ](https://site/path)
  return text.replace(/\]\((\/[^)\s]*)\)/g, (_, href) => `](${siteUrl}${href})`)
}

function jsxAttribute(tag, name) {
  const match = tag.match(new RegExp(`${name}=(?:"([^"]*)"|'([^']*)'|\\{['"]([^'"]*)['"]\\})`))
  return match ? match[1] ?? match[2] ?? match[3] : null
}

// MDX -> plain markdown: imports/exports and JSX components removed (images become markdown images), code fence
// filenames become a "File:" line, the page's H1 is dropped (the caller writes the title), deeper H1s become H2.
export function mdxToMarkdown(source, siteUrl) {
  const { data, body } = splitFrontMatter(source)
  const out = []
  let fence = null
  let inImport = false
  let sawTitle = false

  for (const rawLine of body.split(/\r?\n/)) {
    const line = rawLine.replace(/\s+$/, '')
    if (fence) {
      out.push(rawLine)
      if (line.trim().startsWith(fence) && line.trim().replace(/[`~]/g, '') === '') fence = null
      continue
    }
    const open = line.match(/^(\s*)(`{3,}|~{3,})(.*)$/)
    if (open) {
      fence = open[2]
      const info = open[3].trim()
      const lang = info.split(/\s+/)[0] || ''
      const filename = jsxAttribute(info, 'filename')
      if (filename) {
        if (out.length && out[out.length - 1] !== '') out.push('')
        out.push(`${open[1]}File: \`${filename}\``, '')
      }
      out.push(`${open[1]}${fence}${lang}`)
      continue
    }
    if (inImport) {
      if (/\bfrom\s+['"]/.test(line)) inImport = false
      continue
    }
    if (/^import\s/.test(line)) {
      if (!/\bfrom\s+['"]|^import\s+['"]/.test(line)) inImport = true
      continue
    }
    if (/^export\s/.test(line)) continue

    const image = line.match(/^\s*<Image\b[^>]*\/>\s*$/)
    if (image) {
      const src = jsxAttribute(line, 'src')
      const alt = jsxAttribute(line, 'alt') || ''
      if (src) out.push(`![${alt}](${src.startsWith('/') ? siteUrl + src : src})`)
      continue
    }
    // Lines that only open or close a JSX component (<Steps>, </Steps>, <Callout type="info">, <NotFoundPage />)
    if (/^\s*<\/?[A-Z][\w.]*(\s[^>]*)?\/?>\s*$/.test(line)) continue

    const heading = line.match(/^#\s+(.*)$/)
    if (heading) {
      if (!sawTitle) {
        sawTitle = true
        continue
      }
      out.push(`## ${heading[1]}`)
      continue
    }
    // Removed component lines leave blank runs behind; keep one blank line (outside code only).
    if (line === '' && (out.length === 0 || out[out.length - 1] === '')) continue
    out.push(absolutize(line, siteUrl))
  }

  const markdown = out.join('\n').trim()
  return { data, markdown }
}

function firstHeading(source) {
  const match = splitFrontMatter(source).body.match(/^#\s+(.+)$/m)
  return match ? match[1].trim() : null
}

function build(siteUrl) {
  const { sections, optional } = collectSections()
  const index = [`# ${TITLE}`, '', `> ${SUMMARY}`, '', DETAILS, '']
  const full = [`# ${TITLE}`, '', `> ${SUMMARY}`, '', `Index: ${siteUrl}/llms.txt`, '']
  let count = 0

  for (const section of sections) {
    index.push(`## ${section.title}`, '')
    for (const page of section.pages) {
      const source = fs.readFileSync(page.file, 'utf8')
      const { data, markdown } = mdxToMarkdown(source, siteUrl)
      const url = siteUrl + (page.route === '/' ? '/' : page.route)
      const description = data.description || firstHeading(source) || ''
      if (!data.description) console.warn(`generate-llms: no description in ${path.relative(DOCS_DIR, page.file)}`)
      index.push(`- [${page.title}](${url})${description ? `: ${description}` : ''}`)
      full.push(`# ${page.title}`, `Source: ${url}`, '', markdown, '')
      count++
    }
    index.push('')
  }

  index.push('## Optional', '')
  index.push(`- [All pages in one file](${siteUrl}/llms-full.txt): every page above as markdown`)
  for (const link of optional) index.push(`- [${link.title}](${link.url})`)
  index.push('')

  return { index: index.join('\n'), full: full.join('\n'), count }
}

function main() {
  const args = parseArgs(process.argv.slice(2))
  const { index, full, count } = build(args.siteUrl)
  for (const dir of args.out) {
    fs.mkdirSync(dir, { recursive: true })
    fs.writeFileSync(path.join(dir, 'llms.txt'), index)
    fs.writeFileSync(path.join(dir, 'llms-full.txt'), full)
    console.log(`generate-llms: ${count} pages -> ${path.relative(process.cwd(), dir) || '.'}/llms.txt, llms-full.txt`)
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main()
