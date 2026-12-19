# React + TypeScript + Vite

This template provides a minimal setup to get React working in Vite with HMR and Oxlint.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Oxc](https://oxc.rs)
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/)

## React Compiler

The React Compiler is not enabled on this template because of its impact on dev & build performances. To add it, see [this documentation](https://react.dev/learn/react-compiler/installation).

## Checks

- `npm run lint` runs Oxlint using `.oxlintrc.json`, including the React Hooks and Fast Refresh rules.
- `npm run build` checks types using TypeScript and creates the production bundle with Vite.
