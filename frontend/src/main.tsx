import React from 'react'
import ReactDOM from 'react-dom/client'
import './index.css'
import App from './App'
import { installAchievementProbe } from './services/achievementsApi'
import { captureInstallPrompt } from './services/installApp'

installAchievementProbe()
captureInstallPrompt()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
