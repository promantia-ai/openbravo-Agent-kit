# Extension guide: meeting a requirement without touching core

Rule of thumb: **find the moment, then find the hook at that moment.** Most requirements are
"when X happens, also do / block / show Y". Openbravo exposes many of those moments as extension points.

## The ladder (climb only as far as you must)

| Rung | Mechanism | Upgrade risk | Typical use |
|---|---|---|---|
| 0 | Configuration: preferences, roles, POS terminal type, organization setup | none | behaviour toggles that already exist |
| 1 | Application Dictionary in your module: new tables, `EM_` columns, fields on existing tabs, display/read-only logic, validations, selectors, buttons, processes, messages, menu | low | new data and screens |
| 2 | Template module config script (`configScript.xml`): change properties of *other* modules' AD (hide or reorder a field, swap a callout class, change a default) | low–medium | adjust vendor screens without code |
| 3 | Declared code extension points: Java hooks, DAL event handlers, callouts, action and process handlers, background processes, import processors, POS JS hooks, component providers | low | business rules, validation, side effects |
| 4 | UI composition: new Enyo subkinds (`enyo.kind({name, kind: 'OB.UI.X'})`), new popups/buttons registered into existing containers (`registerPopup`, `.push` into menu/toolbar arrays), new SmartClient views | medium | new UI pieces next to existing ones |
| 5 | Behaviour overrides: Enyo `OB.UI.X.extend({...})` as a statement (changes kind X in place for everyone), JS `prototype` wrapping, `isc.X.addProperties` on existing classes, CDI alternatives / `@Specializes` | high | when no hook exists at that moment |
| 6 | Core patch: `.diff` kept in the custom repo and applied at deploy | highest | nothing else works; also ask the vendor for a hook |

Check `extension-points.md` before moving past rung 3. It lists the hooks your installed version actually fires.

## Finding the example to follow
- Java base class / interface: `grep -n '<SimpleName>' .claude/openbravo/java-index.md` gives where it is defined, a core/vendor
  example (follow this one) and a clean custom example (to see how this project wires it).
- Enyo / Backbone / SmartClient kind, popup, menu/toolbar array, JS hook: `grep -n '<name>' .claude/openbravo/ui-index.md`.
- Never copy from files listed under "Shortcuts found in custom code" or "Upgrade risks" in module-map.md.
The greps in the table below are a fallback when an index has no row.

## Requirement → mechanism

| Requirement looks like… | Use | Find an example (fallback) |
|---|---|---|
| New field on a document / master | AD column `EM_<PFX>_X` + field on the tab (rung 1) | `ls */src-db/database/model/modifiedTables` |
| Hide, reorder or rename a vendor field | template config script (rung 2) or field in your module with display logic | `grep -l columnDataChange */src-db/database/configScript.xml` |
| Validate or derive values on save (any UI or import) | DAL event handler: `extends EntityPersistenceEventObserver`, `onSave/onUpdate/onDelete(@Observes …)` | `grep -rl "extends EntityPersistenceEventObserver"` |
| React to a field change in a backoffice form | callout: `extends SimpleCallout` registered on the AD column | `grep -rl "extends SimpleCallout"` |
| Extra step inside a vendor process (complete invoice, post order…) | Java hook: implement the `…Hook` interface listed in extension-points.md | `grep -rn "implements <HookName>"` |
| New button / process with parameters | AD process definition + `extends BaseProcessActionHandler` | `grep -rl "extends BaseProcessActionHandler"` |
| Scheduled job, batch, integration pull | `extends DalBaseProcess` + process request | `grep -rl "extends DalBaseProcess"` |
| JS needs server data or action | `extends BaseActionHandler`, called with `OB.RemoteCallManager.call` | `grep -rl "extends BaseActionHandler"` |
| POS: block or change an action (add product, pay, save receipt…) | `OB.UTIL.HookManager.registerHook('OBPOS_…')` | see POS hooks table in extension-points.md |
| POS: server-side processing of synced receipts | `OrderLoaderHook` / pre-process hooks | `grep -rn "implements OrderLoaderHook"` |
| POS: new master data on the device | `ProcessHQLQuery` subclass + model in JS | `grep -rl "extends ProcessHQLQuery"` |
| POS: new button, popup or panel | new Enyo subkind (`enyo.kind({name: 'MYPFX.UI.X', kind: 'OB.UI.ModalAction'})`), registered with `registerPopup` or pushed into a menu/toolbar array, loaded by your component provider | ui-index.md "Kinds that get extended", "Popups", "Arrays" |
| Load your JS/CSS at all | `BaseComponentProvider` returning static resources for the right app | same as above |
| Print layout / ticket change | ticket templates in your module, or `OBPRINT_PrePrint` hook | `grep -rn "OBPRINT_"` |

## Rules for the UI layers

**Backoffice (SmartClient, `OB.*`, `isc.*`)**: windows are generated from the AD, so most UI changes are AD changes (rung 1–2).
Custom JS goes in `web/<javapackage>/js/` and is registered by your module's component provider.
Patching `isc.*` classes is rung 5; wrap the original method and call it.

**POS (Enyo-based mobile apps)**: behaviour is extended through `HookManager` hooks. Visual pieces are new subkinds
(`enyo.kind({ name: 'MYPFX.UI.Popup', kind: 'OB.UI.ModalAction', ... })`). Note: `OB.UI.X.extend({...})` written as a
statement is *not* a subkind: Enyo mixes the properties into X's prototype (`enyo.mixin(this.prototype, props)`), so it
changes X everywhere (rung 5). If you must, call `this.inherited(arguments)` in each overridden method. For a plain
function override, save and call the original:
```js
const original = OB.UI.Foo.prototype.bar;
OB.UI.Foo.prototype.bar = function () {
  // custom logic
  return original.apply(this, arguments);
};
```
Every `registerHook` handler must end with `OB.UTIL.HookManager.callbackExecutor(args, callbacks)`, on every path
including errors, or the POS hangs. Set `args.cancelOperation = true` to stop the action.

**POS (newer React / state-API releases)**: if extension-points.md shows `OB.App.StateAPI…` methods, extend through action
preparations / hooks on the state API and React components in the module's own source folder. Read an existing
example in this tree first; this API changed between releases.

## Before you finish
- Owning module chosen (an existing module whose role fits, or a new one with its own DB prefix).
- Rung named and justified; anything at rung 5–6 called out as upgrade risk.
- AD exported, `ant smartbuild` run, and the scenario checked in the UI.
