import { createContext } from 'react'

/** Closes the surrounding dialog as the user asked, with its closing movement. */
export const DismissContext = createContext<() => void>(() => {})
