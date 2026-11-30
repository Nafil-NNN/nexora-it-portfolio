import { createBrowserRouter } from 'react-router'
import { RouterProvider } from 'react-router/dom'
import { Guarded } from './routing/Guarded.tsx'
import { ROUTES } from './routing/access.ts'
import { SessionProvider } from './session/SessionProvider.tsx'

const router = createBrowserRouter(
  ROUTES.map((route) => ({ path: route.path, element: <Guarded key={route.path} route={route} /> })),
)

export default function App() {
  return (
    <SessionProvider>
      <RouterProvider router={router} />
    </SessionProvider>
  )
}
