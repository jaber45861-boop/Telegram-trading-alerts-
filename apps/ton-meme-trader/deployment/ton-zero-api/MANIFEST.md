# TON ZERO API — deployment manifest

Source repository: `jaber45861-boop/TON-Meme-Trader`, branch `feature/ton-zero-agent`,
commit `42a952d54b03d3aa1199a76c8072cd300e3dfafc`.

Every `ton_zero/` file below is byte-identical to that commit and keeps its original
path, so the package path and the original source path are the same string.
`requirements.txt`, `Dockerfile`, `.dockerignore`, `README.md` and this manifest are
new deployment files that do not exist in the repository tree.

Each row records the package path, where the file came from, its size and its
SHA-256 digest, so the archive can be checked against the branch.

## Excluded on purpose

- `ton_zero/tests/` — 22 test modules and fixtures, never imported by the runtime.
- `ton_meme_trader/` — the static Mini App served by Netlify, not by this API.
- `.git/`, `node_modules/`, frontend build output, `TON_ZERO_MVP.zip`, caches, and
  any local SQLite database or user data.
- No credentials of any kind. `TON_ZERO_SESSION_SECRET` is supplied by the hosting
  platform and is absent from this package; only its variable name is documented.
- Files that exist at the repository root but are not needed to run the API
  (`render.yaml`, `netlify.toml`, the root `Dockerfile` used by another platform,
  and the root `requirements.txt`) are replaced by the deployment-specific versions here.

| File (package path) | Original source path | Bytes | SHA-256 |
| --- | --- | --- | --- |
| `.dockerignore` | `(new) deployment/ton-zero-api/.dockerignore` | 200 | `44a6aa71f8aad25aa35cac351f8075d55e4ceaef037da21c301e8ea49177a2c5` |
| `Dockerfile` | `(new) deployment/ton-zero-api/Dockerfile` | 2379 | `239272bcc17f24df990b69a7f2037a0733e2758eaac71832d2d4c85b44c8db0c` |
| `README.md` | `(new) deployment/ton-zero-api/README.md` | 6470 | `d0bb69f2866d678a6b5209e601d5aa3dbe7bce1ffd07911f32f9241ac3afaeec` |
| `requirements.txt` | `(new) deployment/ton-zero-api/requirements.txt` | 666 | `ff7445d5b2835d43c9eb4dd6d738429d761c8a885297e4be1feb4385b0136933` |
| `ton_zero/README.md` | `ton_zero/README.md` | 7233 | `83ccbeb15df64b4457e1f5ba0e9e8a6a4dd867afa4e1db97b378757e7e473bab` |
| `ton_zero/__init__.py` | `ton_zero/__init__.py` | 336 | `44e4bfd6a72c3aceee84ed1d46d3a79365143db7c2a8cdc9419b9d3fd4d388b7` |
| `ton_zero/__main__.py` | `ton_zero/__main__.py` | 199 | `30847d1f3142ff6e725465e34ea293328c1733c1d5427b1ba582921addb45905` |
| `ton_zero/admin.py` | `ton_zero/admin.py` | 8663 | `4b14e098f7dbc6ae5479e6a8647b9ff930b491b4547f79ed1905ea145d1cd963` |
| `ton_zero/agent/__init__.py` | `ton_zero/agent/__init__.py` | 550 | `2e4d1c63e9e955ceb88cfc97bf8fd9a65ad0394cb835905f81936e9b02374d26` |
| `ton_zero/agent/__main__.py` | `ton_zero/agent/__main__.py` | 5489 | `03be021faf20b0675fd5698bdfbeeee26dc670417306c90df1ad52a85618c36f` |
| `ton_zero/agent/config.py` | `ton_zero/agent/config.py` | 4424 | `734c05ce2ab446eb609c0226a44e7e0560d0dbc6b9dd6b25a9091f5616582135` |
| `ton_zero/agent/market.py` | `ton_zero/agent/market.py` | 3013 | `d4e25fb875ac98b21e78e3371ea56e5ab9844529163799ceb525213868f42af8` |
| `ton_zero/agent/scheduler.py` | `ton_zero/agent/scheduler.py` | 12999 | `d6a0a649f2456a6b9dee5503d18d60f00797ce956c30f6c15cd20564e0d6710e` |
| `ton_zero/agent/service.py` | `ton_zero/agent/service.py` | 1870 | `29eb8cfef806603ed6d0345d84f364ae0d8cbf8b91eaca00a67c77e635c15df2` |
| `ton_zero/api/__init__.py` | `ton_zero/api/__init__.py` | 55 | `8e98bf255734c06a9ab0e18c491ef53870f9d457d686f871f413ac61ee744640` |
| `ton_zero/api/auth.py` | `ton_zero/api/auth.py` | 8770 | `80213eef83a8d24e52ff545130d49d8aa7d9e859791c554f9c3c93586633ed00` |
| `ton_zero/api/oauth.py` | `ton_zero/api/oauth.py` | 8654 | `075ed622b067eff9e5798ebf189ecd9e480e23731c29bc73c378a6c9a1cbe4c7` |
| `ton_zero/api/passwords.py` | `ton_zero/api/passwords.py` | 6497 | `ad6094e0fe5094bc74d864f2c2694fe555b530364ba256c3dd670366d7d7dd28` |
| `ton_zero/api/server.py` | `ton_zero/api/server.py` | 49184 | `acb8932c4ece21c725f211c5e6b7ff5696096b4daf3ada11efc6e3922eea2e54` |
| `ton_zero/api/strategy_server.py` | `ton_zero/api/strategy_server.py` | 15817 | `178f60bf0f00ff38498e14282a0f6006f3c8909f0814a21e4effceaa136905b2` |
| `ton_zero/config.py` | `ton_zero/config.py` | 10346 | `4d12a268e219831cf3bbfff0865c35401472117f32b892786270632986575d21` |
| `ton_zero/docs/dashboard.md` | `ton_zero/docs/dashboard.md` | 4996 | `c03933e9fca0587f8b984f9ed016277f783235cd45bec16c816cd22e6b0f9a14` |
| `ton_zero/docs/independent-auth.md` | `ton_zero/docs/independent-auth.md` | 16335 | `73e94ee9979e98316544e3778a78afd788d4f1ca97c4955e5fff11582306b166` |
| `ton_zero/docs/private-validation.md` | `ton_zero/docs/private-validation.md` | 7788 | `c4de70b0329d402ca2197c3eb1ccedb9042e3b2fff28345c3110529c09bf292d` |
| `ton_zero/docs/scheduler.md` | `ton_zero/docs/scheduler.md` | 4976 | `8c93d46d0fc32a7bccbf5efcd7b93f84e881f8e8f2efbd972ebd4eb9594333bc` |
| `ton_zero/docs/security-model.md` | `ton_zero/docs/security-model.md` | 6510 | `f4321e7718f3c6e2f9026183a3cfc3306a4b25ef58208d6d8ccbc018c0552fa0` |
| `ton_zero/docs/strategy-api.md` | `ton_zero/docs/strategy-api.md` | 6712 | `11ec1677b1c987261b413670246960db697dd8084ecd13e80c76af8f2220b356` |
| `ton_zero/errors.py` | `ton_zero/errors.py` | 1971 | `a37aa5f757128d24383e457e8ca026469bc990424573b9c3a125365703d89d5c` |
| `ton_zero/limits.py` | `ton_zero/limits.py` | 3401 | `ccba06743eb988ce7774cfbc5790bd32602cf3bea01d075427417569b608e379` |
| `ton_zero/market/__init__.py` | `ton_zero/market/__init__.py` | 274 | `9cbb4dacfef16080d09186a002158c5311977ac25b5a482ea2764febbb922c93` |
| `ton_zero/market/dexscreener.py` | `ton_zero/market/dexscreener.py` | 14783 | `331021d1667869c3b04f75530af03971bba74807a2630fec51138c7e62cd5651` |
| `ton_zero/market/http.py` | `ton_zero/market/http.py` | 2126 | `f1994067dbd7c8334759ddca592aca340602f5e6be1b56b6acbdf9c91e50b0d3` |
| `ton_zero/market/models.py` | `ton_zero/market/models.py` | 9303 | `9c0d029a7c8ed8bc1123efbcfb188f49f87e942138b741307b8a020412398531` |
| `ton_zero/market/ratelimit.py` | `ton_zero/market/ratelimit.py` | 1254 | `8fc8fbcc98f3775795bd77899453063252ef9acf4f564435329b2360478ffd71` |
| `ton_zero/market/service.py` | `ton_zero/market/service.py` | 3681 | `535e34c3f891b647a67a3e538cb2e4e1043dea06c9c80832e3b9e21a2b8af078` |
| `ton_zero/money.py` | `ton_zero/money.py` | 1909 | `34925db387ae905b5f4a2efc69a4c8693b630a234b2cf5a0d877d4c85ccbb786` |
| `ton_zero/paper/__init__.py` | `ton_zero/paper/__init__.py` | 166 | `30b6de22d7ed857d6e32267dca88e269a252c4d4d75fa1e94ad2493b9f567b01` |
| `ton_zero/paper/engine.py` | `ton_zero/paper/engine.py` | 28365 | `843fd3bcb6b75c406ede5ea7b5c9d03b322c1304e7c83dcc1ee27ab4d37a1c0c` |
| `ton_zero/risk/__init__.py` | `ton_zero/risk/__init__.py` | 355 | `a72fd1f0163c7087b31f176d4bd2a8a29a6f68ce3eca447439e453ff2ac010af` |
| `ton_zero/risk/engine.py` | `ton_zero/risk/engine.py` | 23170 | `9d92a50785e454a823723dd46c27df4da9b4d2ce3e37472a70995e8dc16e2e93` |
| `ton_zero/signals/__init__.py` | `ton_zero/signals/__init__.py` | 993 | `6642190cd045d9f4a345ca92e6aa0563134969eda8970655f7df9fea7b20f0ab` |
| `ton_zero/signals/history.py` | `ton_zero/signals/history.py` | 1992 | `d32de77229432600e1cda2ecd4bc74f9b74fba5a338d2b01e67cbc4a0fc6fcea` |
| `ton_zero/signals/models.py` | `ton_zero/signals/models.py` | 11081 | `b8c28071780f9e1cb4a0fa5b224670e9d372ffc524b30060a944aaf7954f122e` |
| `ton_zero/signals/service.py` | `ton_zero/signals/service.py` | 14187 | `f5b57a4ec606fec8113db1ed1cfe4e3a5e888e60a1263256d1b7ea4296e7bb45` |
| `ton_zero/signals/store.py` | `ton_zero/signals/store.py` | 15175 | `ed9b79abe70c2f3fea25d61b4f0adbf6e76184d1b3bb98ffd1a77a1aaa03d63b` |
| `ton_zero/storage.py` | `ton_zero/storage.py` | 25740 | `7799274afad36e9f9f50b56ea3019cff1bf12bfa026f02e530fcf43d16567797` |
| `ton_zero/strategies/__init__.py` | `ton_zero/strategies/__init__.py` | 984 | `7878aecd78e2cb7876cfefbb958f7530f37f59c5a5ebea74c00236b5dbc6615d` |
| `ton_zero/strategies/base.py` | `ton_zero/strategies/base.py` | 1804 | `610b8a72cd692295462a540c6b4a7024c44ddc7bcaf1a4854535b5ca2280e862` |
| `ton_zero/strategies/engine.py` | `ton_zero/strategies/engine.py` | 8754 | `b04f42a0022999b14877893eff23e630b80242f42ec21b9837439f51e440ef41` |
| `ton_zero/strategies/liquidity_growth.py` | `ton_zero/strategies/liquidity_growth.py` | 4171 | `b4a86bf03cccf0d550e2151838c65332ce41792f8c63ebcbc0fdd6d8feec1966` |
| `ton_zero/strategies/models.py` | `ton_zero/strategies/models.py` | 6661 | `31cee9e40be465adc6a802293b92272df419494573a6ca6dd1e81d258d739cf6` |
| `ton_zero/strategies/momentum.py` | `ton_zero/strategies/momentum.py` | 5733 | `76c211ebcc5a8b41a6b9ae003edbc4d19a42ac0ab356bc8aef044bc2bd6787f4` |
| `ton_zero/strategies/pressure.py` | `ton_zero/strategies/pressure.py` | 4175 | `eddd31383bf2fac66c743c23d28877721a234a84785fc2c3bb732c5e30c47ac5` |
| `ton_zero/strategies/reversal.py` | `ton_zero/strategies/reversal.py` | 4296 | `a8456d2d1722f7f537cc490e19a42a9edd866a37a864d6e321692991dde311a4` |
| `ton_zero/strategies/sizing.py` | `ton_zero/strategies/sizing.py` | 2569 | `dbefaf64c0386e9f2769abf19d8d04acf4775c1d6e415fac5e44f86524979906` |
| `ton_zero/strategies/volume_breakout.py` | `ton_zero/strategies/volume_breakout.py` | 4057 | `e90665e8cc7391bd3a4358b5e219a048072b52b1880f87788071e8e67c73c7bc` |
| `ton_zero/ton.py` | `ton_zero/ton.py` | 4801 | `ca2fba747a9c9131de814420f54db49ed3d0c02cfddacef1c3d3c0bac0bba6f0` |
