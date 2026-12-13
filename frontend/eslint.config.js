import pluginVue from 'eslint-plugin-vue'

export default [
  ...pluginVue.configs['flat/recommended'],
  {
    rules: {
      'vue/multi-word-component-names': 'off',
      'vue/require-default-prop': 'off',
    },
  },
  {
    // Raw-HTML sinks. The portal renders text, and shows server HTML only in
    // sandboxed `srcdoc` iframes; a sink added anywhere else is the one way an
    // untrusted string could run in the page, so each one fails lint. A real
    // need takes a reasoned `eslint-disable-next-line` (see Notifications.vue).
    files: ['src/**/*.{js,vue}'],
    rules: {
      'vue/no-v-html': 'error',
      'vue/no-restricted-v-bind': [
        'error',
        {
          argument: '/^(innerHTML|outerHTML)$/',
          message: 'Bind text, or put server HTML in a sandboxed srcdoc iframe.',
        },
      ],
      'no-restricted-properties': [
        'error',
        { property: 'innerHTML', message: 'Raw HTML sink. Set textContent, or use a sandboxed srcdoc iframe.' },
        { property: 'outerHTML', message: 'Raw HTML sink. Set textContent, or use a sandboxed srcdoc iframe.' },
      ],
      'no-restricted-syntax': [
        'error',
        {
          selector: "CallExpression[callee.property.name='insertAdjacentHTML']",
          message: 'Raw HTML sink. Create elements and set textContent instead.',
        },
        {
          selector: "CallExpression[callee.object.name='document'][callee.property.name=/^(write|writeln)$/]",
          message: 'Raw HTML sink. Create elements and set textContent instead.',
        },
        {
          selector: 'Property[key.name=/^(innerHTML|outerHTML)$/], Property[key.value=/^(innerHTML|outerHTML)$/]',
          message: 'Raw HTML sink in a render-function prop. Pass children, not HTML.',
        },
      ],
    },
  },
  {
    ignores: ['dist/**', 'node_modules/**'],
  },
]
