import {createContext,useContext} from 'react'

export const AccessContext=createContext(null)
export const useViewer=()=>useContext(AccessContext)
export function useCan(){
  const viewer=useViewer()
  return right=>!!(viewer?.owner||viewer?.tabs?.includes(right.split('.')[0])&&viewer?.permissions?.includes(right))
}
