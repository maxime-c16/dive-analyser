import XrayOverlay from './components/XrayOverlay'
import { createBrowserRouter, RouterProvider } from 'react-router-dom'
import Router from './router'
import AchievementToaster from './components/achievements/AchievementToaster'
import { AuthProvider } from './contexts/AuthContext'
import { I18nProvider } from './i18n/I18nProvider'

// The toaster links to the profile, so it must render inside the router.
const appRouter = createBrowserRouter(
  [{ path: '*', element: <><Router /><AchievementToaster /><XrayOverlay /></> }],
  { future: { v7_relativeSplatPath: true } },
)

function App() {
  return (
    <I18nProvider>
      <AuthProvider>
        <RouterProvider router={appRouter} future={{ v7_startTransition: true }} />
      </AuthProvider>
    </I18nProvider>
  )
}

export default App
