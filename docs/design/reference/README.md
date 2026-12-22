# Design references

[VoltAgent/awesome-design-md](https://github.com/VoltAgent/awesome-design-md) (MIT) holds DESIGN.md files that describe well-known products' visual systems: colors, type, spacing, components. A copy used to live here; read them there instead (we looked at commit `3b60532`).

They are reference material for ideas, like how a mature product handles a pattern. They are not MavRadar's design:

- MavRadar's design lives in `docs/design/SPECS.md` and `docs/design/tokens.json` and always wins.
- Don't copy another brand's identity (its palette, typefaces or signature components) into MavRadar or the blog site.
- Brand colors still have to pass `app/src/constants/__tests__/theme.test.ts`, so nothing borrowed can read as a crossing state.
