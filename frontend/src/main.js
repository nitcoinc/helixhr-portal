import './index.css'

import { createApp } from 'vue'
import router from './router'
import App from './App.vue'

import { setConfig, resourcesPlugin } from 'frappe-ui'
import { apiRequest } from './lib/api'

let app = createApp(App)

setConfig('resourceFetcher', apiRequest)

// A failed API call is already on screen (AsyncState shows it, and logs it
// with its section), so its rejection from a fire-and-forget fetch is not an
// uncaught error. Anything without `helixhrMethod` is a real bug and stays
// loud in the console.
window.addEventListener('unhandledrejection', (event) => {
  if (event.reason?.helixhrMethod) event.preventDefault()
})
app.config.errorHandler = (error, _instance, info) => {
  console.error(`[helixhr] ${router.currentRoute.value.path} (${info})`, error)
}

app.use(router)
app.use(resourcesPlugin)

app.mount('#app')
