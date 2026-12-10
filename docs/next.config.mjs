import nextra from 'nextra'

const isDev = process.env.NODE_ENV !== 'production';

const withSuperApp = nextra({
  theme: 'nextra-theme-docs',
  themeConfig: './theme.config.tsx',
  // latex: true,
  flexsearch: {
    codeblocks: true
  },
  defaultShowCopyCode: true,
  codeHighlight: true,
  readingTime: true,
  staticImage: true,
})

export default withSuperApp({
  reactStrictMode: true,
  eslint: {
    // ESLint behaves weirdly in this monorepo.
    ignoreDuringBuilds: true
  },
  // Pages that moved or were merged in the docs restructure; old links keep working.
  redirects: () => [
    { source: '/community-projects/basic-project', destination: '/create-a-project', permanent: true },
    { source: '/projects/publish-a-project-template', destination: '/contribute-back', permanent: true },
    { source: '/projects/pull-template-changes', destination: '/update-from-templates', permanent: true },
    { source: '/projects/push-template-changes', destination: '/contribute-back', permanent: true },
    { source: '/apps/publish-an-app-template', destination: '/contribute-back', permanent: true },
    { source: '/apps/pull-template-changes', destination: '/update-from-templates', permanent: true },
    { source: '/apps/push-template-changes', destination: '/contribute-back', permanent: true },
    { source: '/community-apps/admin-portal/admin-actions/:slug*', destination: '/admin-portal/admin-actions', permanent: true },
    { source: '/community-apps/celery-tasks/configuration', destination: '/celery-tasks/getting-started', permanent: true },
    { source: '/community-apps/:app(admin-portal|authentication|celery-tasks)/:slug*', destination: '/:app/:slug*', permanent: true },
    { source: '/django-tutorials/fields-validation', destination: '/django-tutorials/django-models', permanent: true },
  ],
  images: {
    loader: 'custom',
    loaderFile: './imageLoader.js',
  },
})
