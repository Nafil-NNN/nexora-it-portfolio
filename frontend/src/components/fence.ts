import { createContext } from 'react'

/** True while who is signed in is in doubt: dialogs close and nothing can be used. */
export const FenceContext = createContext(false)
