import { createContext } from 'react'

// Native modal dialogs own the top layer, including their portalled picker menus.
export const PickerContainer = createContext<HTMLDialogElement | null>(null)
