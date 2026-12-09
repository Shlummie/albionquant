using System;
using System.Linq;
using AlbionMultiboxer;

namespace Multiboxer.Tests
{
    public static class ClientTrackerTests
    {
        private const int GamePid = 100;
        private const int BattlEyePid = 200;

        private static string Slots(ClientTracker t) => string.Join(",", t.Clients.Select(c => c.Slot));

        public static void OnlyVisibleUnownedUnityWindowsOfAlbionProcessesCount()
        {
            var fake = new FakeWindows();
            fake.AlbionPids.Add(GamePid);
            fake.AlbionPids.Add(BattlEyePid); // a listed pid that has no client window
            fake.AlbionPids.Add(fake.CurrentProcessId);
            var client = fake.Add(GamePid);
            fake.Add(GamePid, w => w.Visible = false);                 // hidden helper window
            fake.Add(GamePid, w => w.Owner = client.Handle);           // owned popup
            fake.Add(GamePid, w => w.Class = "#32770");                // a dialog of the game
            fake.Add(300);                                             // another Unity game
            fake.Add(fake.CurrentProcessId);                           // our own window

            var tracker = new ClientTracker(fake);
            tracker.Scan();
            Assert.Equal(1, tracker.Clients.Count, "exactly one client");
            Assert.Equal(client.Handle, tracker.Clients[0].Handle, "the real client window");
            Assert.Equal(1, tracker.Clients[0].Slot, "takes slot 1");
            Assert.Equal("Albion Online Client", tracker.Clients[0].Title, "title read");
            Assert.Equal(GamePid, tracker.Clients[0].ProcessId, "pid recorded");
        }

        public static void NoAlbionProcessMeansNoClients()
        {
            var fake = new FakeWindows();
            fake.Add(GamePid);
            var tracker = new ClientTracker(fake);
            Assert.False(tracker.Scan(), "no change when nothing is running");
            Assert.Equal(0, tracker.Clients.Count, "a UnityWndClass window without an Albion process is ignored");
        }

        public static void NewClientTakesLowestFreeSlotAndFreedSlotIsReused()
        {
            var fake = new FakeWindows();
            fake.AlbionPids.AddRange(new[] { 1, 2, 3, 4 });
            var a = fake.Add(1);
            var b = fake.Add(2);
            var c = fake.Add(3);
            var tracker = new ClientTracker(fake);
            tracker.Scan();
            Assert.Equal("1,2,3", Slots(tracker), "three clients take slots 1-3");

            fake.Close(b);
            Assert.True(tracker.Scan(), "closing a client is a change");
            Assert.Equal("1,3", Slots(tracker), "slot 2 freed, others keep theirs");
            Assert.Equal(c.Handle, tracker.FindBySlot(3)!.Handle, "client 3 still in slot 3");
            Assert.True(tracker.FindBySlot(2) == null, "slot 2 empty");

            var d = fake.Add(4);
            tracker.Scan();
            Assert.Equal("1,2,3", Slots(tracker), "new client fills the gap");
            Assert.Equal(d.Handle, tracker.FindBySlot(2)!.Handle, "new client took slot 2");
            Assert.Equal(a.Handle, tracker.FindBySlot(1)!.Handle, "client 1 unchanged");
        }

        public static void SlotsStableAcrossScansAndChangedOnlyOnSetChange()
        {
            var fake = new FakeWindows();
            fake.AlbionPids.AddRange(new[] { 1, 2, 3 });
            var a = fake.Add(1);
            var b = fake.Add(2);
            var c = fake.Add(3);
            var tracker = new ClientTracker(fake);
            int events = 0;
            tracker.Changed += (s, e) => events++;
            tracker.Scan();
            Assert.Equal(1, events, "first scan raises Changed");
            var before = tracker.Clients.ToDictionary(x => x.Handle, x => x.Slot);

            // Z-order changes (another client activated) and title changes must not move slots.
            fake.Windows.Reverse();
            b.Title = "Albion Online Client (renamed)";
            for (int i = 0; i < 5; i++)
                Assert.False(tracker.Scan(), "rescan without set change reports no change");
            Assert.Equal(1, events, "no extra Changed events");
            foreach (var x in tracker.Clients)
                Assert.Equal(before[x.Handle], x.Slot, "slot stable for " + x.Handle);
            Assert.Equal("1,2,3", Slots(tracker), "list ordered by slot");

            fake.Close(a);
            tracker.Scan();
            Assert.Equal(2, events, "closing raises Changed once");
            Assert.Equal(c.Handle, tracker.FindBySlot(3)!.Handle, "remaining client keeps slot 3");
        }

        public static void TenthClientIsListedWithoutSlot()
        {
            var fake = new FakeWindows();
            for (int pid = 1; pid <= 10; pid++)
            {
                fake.AlbionPids.Add(pid);
                fake.Add(pid);
            }
            var tracker = new ClientTracker(fake);
            tracker.Scan();
            Assert.Equal(10, tracker.Clients.Count, "all ten listed");
            Assert.Equal("1,2,3,4,5,6,7,8,9,0", Slots(tracker), "tenth client has no slot and is listed last");
            var tenth = tracker.Clients[9];
            Assert.False(tenth.HasSlot, "tenth has no slot/hotkey");

            // When a slot frees, the waiting client gets it.
            var slot4 = tracker.FindBySlot(4)!;
            fake.Close(fake.Windows.First(w => w.Handle == slot4.Handle));
            Assert.True(tracker.Scan(), "change reported");
            Assert.Equal(9, tracker.Clients.Count, "nine left");
            Assert.Equal(tenth.Handle, tracker.FindBySlot(4)!.Handle, "waiting client took freed slot 4");
            Assert.True(tracker.Clients.All(x => x.HasSlot), "everyone has a slot now");
        }

        public static void ClientsOfOneProcessWithSeveralWindowsAreSeparate()
        {
            var fake = new FakeWindows();
            fake.AlbionPids.Add(GamePid);
            fake.Add(GamePid);
            fake.Add(GamePid);
            var tracker = new ClientTracker(fake);
            tracker.Scan();
            Assert.Equal("1,2", Slots(tracker), "each qualifying window is a client");
            Assert.True(tracker.FindByHandle(IntPtr.Zero) == null, "lookup of unknown handle is null");
        }
    }
}
