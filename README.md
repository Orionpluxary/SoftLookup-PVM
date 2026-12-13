# SoftLookup-PVM

Opt-in CPython (`v3.16.0a2`) VM mode resolving missing dictionary keys and object attributes to `None` while counting miss telemetry.

---

## Why It Exists

When ingesting sparse JSON records or nested objects in Python, missing fields normally raise `KeyError` or `AttributeError` unless wrapped in chained `.get()` calls, `getattr()`, or `try ... except` blocks. `SoftLookup-PVM` provides an opt-in VM-level toggle (`with soft_lookup():` / `sys.set_soft_lookup(True)`) that intercepts missing dict key and object attribute lookups in C and returns `None` while tracking `soft_key_misses` and `soft_attr_misses`. *(No performance benchmarks against `.get()` or `try ... except` were executed in this session.)*

---

## Quick Start

```bash
# 1. Clone this repository
git clone https://github.com/Orionpluxary/SoftLookup-PVM.git
cd SoftLookup-PVM

# 2. Option A: Install pre-built WSL/Linux tarball into /opt/softlookup-pvm -> /usr/local/bin/softlookup-python
bash scripts/install.sh

#    Option B: Clone pinned CPython (v3.16.0a2), patch, and build from source
git clone --depth 1 --branch v3.16.0a2 https://github.com/python/cpython.git ~/cpython-src
python3 scripts/apply_patch.py ~/cpython-src
bash scripts/build.sh ~/cpython-src
```

Commands verified in this session against `/usr/local/bin/softlookup-python`:

```bash
# Check runtime banner
softlookup-python -c "import sys; print(sys.version)"

# Run basic dict + attribute demo (and compare with standard python3)
softlookup-python examples/01_basic_dict_and_attr.py
python3 examples/01_basic_dict_and_attr.py

# Run runtime test suite and offline SDK/patcher unit tests
softlookup-python tests/test_softlookup.py -v
python3 -m unittest tests/test_client_and_patcher.py -v
```

---

## Example Output

Observed in WSL Ubuntu against `/usr/local/bin/softlookup-python` (`3.16.0a2+dev`):

```text
$ softlookup-python -c "import sys; print(sys.version)"
3.16.0a2+dev (heads/main-dirty:a46c65c, Nov 24 2026, 02:02:17) [GCC 15.2.0, SoftLookup-PVM]

$ softlookup-python examples/01_basic_dict_and_attr.py
Runtime Version: 3.16.0a2+dev (heads/main-dirty:a46c65c, Nov 24 2026, 02:02:17) [GCC 15.2.0, SoftLookup-PVM]
[SoftLookup-PVM Detected] Enabling soft-lookup mode...

--- Reading Dictionary Keys ---
user_dict['name']     (existing) -> Jane Doe
user_dict['nickname'] (missing)  -> None

--- Reading Object Attributes ---
profile.bio           (existing) -> Open source contributor
profile.avatar_url    (missing)  -> None

--- Telemetry ---
Telemetry: {'soft_key_misses': 1, 'soft_attr_misses': 1}

[SUCCESS] Completed all lookups!

$ python3 examples/01_basic_dict_and_attr.py
Runtime Version: 3.14.4 (main, Jun 18 2026, 14:25:02) [GCC 15.2.0]
[Standard Python Detected] Running in default strict mode...

--- Reading Dictionary Keys ---
user_dict['name']     (existing) -> Jane Doe
Traceback (most recent call last):
  File ".../examples/01_basic_dict_and_attr.py", line 128, in <module>
    main()
    ~~~~^^
  File ".../examples/01_basic_dict_and_attr.py", line 111, in main
    nickname = user_dict["nickname"]  # In standard Python, raises KeyError here!
               ~~~~~~~~~^^^^^^^^^^^^
KeyError: 'nickname'

$ softlookup-python tests/test_softlookup.py -v
...
----------------------------------------------------------------------
Ran 7 tests in 0.002s

OK

$ python3 -m unittest tests/test_client_and_patcher.py -v
test_apply_patch_all_files_and_idempotent ... ok
test_apply_patch_raises_on_missing_anchor ... ok
test_client_context_manager_restores_state_on_exception ... ok
test_client_fallback_on_standard_python ... ok
----------------------------------------------------------------------
Ran 4 tests in 0.119s

OK
```

---

## How It Works

* `src/pycore_softlookup.h` & `src/softlookup.c`: Hold the global `_soft_lookup_enabled` flag and `soft_key_misses` / `soft_attr_misses` counters.
* `Objects/dictobject.c` (`_PyDict_SubscriptKnownHash`) & `Objects/abstract.c` (`PyObject_GetItem`): When soft-lookup is enabled and a `KeyError` occurs on a lookup, clear the exception, increment `soft_key_misses`, and return `Py_None`.
* `Objects/object.c` (`PyObject_GetAttr` / `_PyObject_GetAttrStackRef`): When soft-lookup is enabled and an `AttributeError` occurs, clear the exception, increment `soft_attr_misses`, and return `Py_None`.
* `Python/sysmodule.c`: Exposes `sys.set_soft_lookup(bool)`, `sys.get_soft_lookup()`, `sys.get_soft_lookup_stats()`, and `sys.reset_soft_lookup_stats()`.
* `src/runtime_client.py`: Provides the `soft_lookup(auto_reset_stats=...)` context manager that saves/restores the previous mode even on exceptions.

```mermaid
flowchart TD
    A["Dict Key or Attribute Lookup"] --> B{"Missing Key or Attribute?"}
    B -- No --> C["Return Value Normally"]
    B -- Yes --> D{"Soft-Lookup Enabled?"}
    D -- "No (Default Strict)" --> E["Raise KeyError / AttributeError"]
    D -- Yes --> F["Clear Exception + Increment Miss Counter + Return None"]
```

---

## Limitations

* **`PVM_SOFT_LOOKUP=1` fails during interpreter startup:** Running `PVM_SOFT_LOOKUP=1 softlookup-python ...` crashes in `_PyImport_InitCore` (`TypeError: 'NoneType' object is not iterable`) because CPython's bootstrap `importlib` relies on `AttributeError` rather than `None`. Always enable soft-lookup dynamically after startup (`with soft_lookup():` or `sys.set_soft_lookup(True)`).
* **`hasattr()` and `getattr(obj, name, default)` semantics:** Because missing attributes yield `None` instead of `AttributeError`, `hasattr()` returns `True` and `getattr(obj, "missing", default)` returns `None` while enabled. Avoid running external stdlib/library code inside `with soft_lookup():`.
* **Global C state & non-atomic counters:** `_soft_lookup_enabled` and telemetry counters are `static volatile` process globals without atomic CAS increments or per-thread isolation.
* **Non-lookup errors unaffected:** Unhashable dict keys (`TypeError`), sequence `IndexError`, and other runtime exceptions still raise as usual.
* **Pre-built runtime vs. source build:** Runtime tests above ran against the pre-built WSL `/opt/softlookup-pvm` binary (`3.16.0a2+dev`); `scripts/apply_patch.py` was verified cleanly against a fresh `v3.16.0a2` clone (unmodified Python raises `RuntimeError` in `soft_lookup()`).

---

## License

Dual-licensed (see [`LICENSE`](LICENSE)): CPython C/header modifications follow the Python Software Foundation License Version 2 (`PSFL-2.0`); original Python client, patcher, scripts, examples, and tests are licensed under the MIT License.

---

## Credits

* **Upstream CPython:** Built on [python/cpython (`v3.16.0a2`)](https://github.com/python/cpython/tree/v3.16.0a2), licensed under the [Python Software Foundation License Version 2 (`PSFL-2.0`)](https://github.com/python/cpython/blob/v3.16.0a2/LICENSE).
