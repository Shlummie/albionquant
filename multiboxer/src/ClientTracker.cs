using System;
using System.Collections.Generic;
using System.Linq;

namespace AlbionMultiboxer
{
    /// <summary>One Albion Online client window.</summary>
    public sealed class AlbionClient
    {
        public AlbionClient(IntPtr handle, int processId, int slot, string title)
        {
            Handle = handle;
            ProcessId = processId;
            Slot = slot;
            Title = title;
        }

        public IntPtr Handle { get; }
        public int ProcessId { get; }

        /// <summary>1–9, or 0 when every slot is taken (no slot, no hotkey).</summary>
        public int Slot { get; }

        public string Title { get; }

        public bool HasSlot => Slot > 0;
    }

    /// <summary>
    /// Finds Albion client windows and gives each a stable slot 1–9.
    /// A client is a visible, unowned top-level <c>UnityWndClass</c> window of an <c>Albion-Online</c>
    /// process. A new client takes the lowest free slot; a slot is freed when its window closes.
    /// </summary>
    public sealed class ClientTracker
    {
        public const string ClientWindowClass = "UnityWndClass";
        public const int MaxSlots = 9;

        private readonly INativeWindows _native;
        private readonly Dictionary<IntPtr, int> _slots = new Dictionary<IntPtr, int>();
        private readonly List<IntPtr> _unslotted = new List<IntPtr>();
        private IReadOnlyList<AlbionClient> _clients = Array.Empty<AlbionClient>();

        public ClientTracker(INativeWindows native)
        {
            _native = native ?? throw new ArgumentNullException(nameof(native));
        }

        /// <summary>Slotted clients by slot, then unslotted clients in arrival order.</summary>
        public IReadOnlyList<AlbionClient> Clients => _clients;

        /// <summary>Raised by <see cref="Scan"/> only when the set of clients or their slots changed.</summary>
        public event EventHandler? Changed;

        public AlbionClient? FindBySlot(int slot) => _clients.FirstOrDefault(c => c.Slot == slot && slot > 0);

        public AlbionClient? FindByHandle(IntPtr handle) => _clients.FirstOrDefault(c => c.Handle == handle);

        /// <summary>Rescans windows. Returns true (and raises <see cref="Changed"/>) when the set changed.</summary>
        public bool Scan()
        {
            var pids = new HashSet<int>(_native.GetAlbionProcessIds());
            pids.Remove(_native.CurrentProcessId);

            var found = new List<IntPtr>();
            var info = new Dictionary<IntPtr, (int pid, string title)>();
            if (pids.Count > 0)
            {
                foreach (var hwnd in _native.EnumTopLevelWindows())
                {
                    if (info.ContainsKey(hwnd))
                        continue;
                    int pid = _native.GetWindowProcessId(hwnd);
                    if (!pids.Contains(pid))
                        continue;
                    if (!_native.IsVisible(hwnd))
                        continue;
                    if (_native.GetOwner(hwnd) != IntPtr.Zero)
                        continue;
                    if (!string.Equals(_native.GetClassName(hwnd), ClientWindowClass, StringComparison.Ordinal))
                        continue;
                    found.Add(hwnd);
                    info[hwnd] = (pid, _native.GetWindowText(hwnd));
                }
            }

            bool changed = false;
            var present = new HashSet<IntPtr>(found);

            foreach (var gone in _slots.Keys.Where(h => !present.Contains(h)).ToList())
            {
                _slots.Remove(gone);
                changed = true;
            }
            if (_unslotted.RemoveAll(h => !present.Contains(h)) > 0)
                changed = true;

            // Clients waiting without a slot get freed slots first, in arrival order.
            for (int i = 0; i < _unslotted.Count;)
            {
                int free = LowestFreeSlot();
                if (free == 0)
                    break;
                _slots[_unslotted[i]] = free;
                _unslotted.RemoveAt(i);
                changed = true;
            }

            foreach (var hwnd in found)
            {
                if (_slots.ContainsKey(hwnd) || _unslotted.Contains(hwnd))
                    continue;
                int free = LowestFreeSlot();
                if (free > 0)
                    _slots[hwnd] = free;
                else
                    _unslotted.Add(hwnd);
                changed = true;
            }

            var list = _slots.OrderBy(kv => kv.Value)
                .Select(kv => new AlbionClient(kv.Key, info[kv.Key].pid, kv.Value, info[kv.Key].title))
                .Concat(_unslotted.Select(h => new AlbionClient(h, info[h].pid, 0, info[h].title)))
                .ToList();
            _clients = list;

            if (changed)
                Changed?.Invoke(this, EventArgs.Empty);
            return changed;
        }

        private int LowestFreeSlot()
        {
            for (int s = 1; s <= MaxSlots; s++)
            {
                if (!_slots.ContainsValue(s))
                    return s;
            }
            return 0;
        }
    }
}
