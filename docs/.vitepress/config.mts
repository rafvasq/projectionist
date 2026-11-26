import { defineConfig } from 'vitepress'

const base = process.env.DOCS_BASE || '/projectionist/'

export default defineConfig({
  title: 'Projectionist',
  description: 'Run your Plex library from chat.',
  base,
  cleanUrls: true,

  head: [
    ['link', { rel: 'preconnect', href: 'https://fonts.googleapis.com' }],
    ['link', { rel: 'preconnect', href: 'https://fonts.gstatic.com', crossorigin: '' }],
    [
      'link',
      {
        rel: 'stylesheet',
        href: 'https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap'
      }
    ]
  ],

  themeConfig: {
    siteTitle: 'Projectionist',

    nav: [
      { text: 'Quickstart', link: '/' },
      { text: 'Configuration', link: '/configuration' },
      { text: 'Channels', link: '/channels/', activeMatch: '^/channels/' },
      { text: 'Sources', link: '/sources/', activeMatch: '^/sources/' },
      { text: 'Plugins', link: '/plugins/', activeMatch: '^/plugins/' },
      { text: 'Architecture', link: '/architecture' }
    ],

    sidebar: [
      {
        text: 'Getting Started',
        items: [
          { text: 'Overview & Quickstart', link: '/' },
          { text: 'Configuration', link: '/configuration' }
        ]
      },
      {
        text: 'Channels',
        items: [
          { text: 'Overview', link: '/channels/' },
          { text: 'Telegram', link: '/channels/telegram' },
          { text: 'Discord', link: '/channels/discord' },
          { text: 'WhatsApp', link: '/channels/whatsapp' }
        ]
      },
      {
        text: 'Sources',
        items: [
          { text: 'Overview', link: '/sources/' },
          { text: 'Letterboxd', link: '/sources/letterboxd' }
        ]
      },
      {
        text: 'Plugins',
        items: [
          { text: 'Overview', link: '/plugins/' },
          { text: 'Cleaner', link: '/plugins/cleaner' },
          { text: 'Curator', link: '/plugins/curator' },
          { text: 'Digest', link: '/plugins/digest' }
        ]
      },
      {
        text: 'Internals',
        items: [
          { text: 'Architecture', link: '/architecture' },
          { text: 'Extending Projectionist', link: '/extending' }
        ]
      }
    ],

    outline: {
      level: [2, 3],
      label: 'On this page'
    },

    search: {
      provider: 'local'
    },

    socialLinks: [
      { icon: 'github', link: 'https://github.com/rafvasq/projectionist' }
    ],

    docFooter: {
      prev: 'Previous',
      next: 'Next'
    }
  }
})
