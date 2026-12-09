using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;

namespace Multiboxer.Tests
{
    /// <summary>Thrown by <see cref="Assert"/> on failure.</summary>
    internal sealed class AssertFailed : Exception
    {
        public AssertFailed(string message) : base(message) { }
    }

    internal static class Assert
    {
        public static void True(bool condition, string message)
        {
            if (!condition)
                throw new AssertFailed(message);
        }

        public static void False(bool condition, string message) => True(!condition, message);

        public static void Equal<T>(T expected, T actual, string message)
        {
            if (!EqualityComparer<T>.Default.Equals(expected, actual))
                throw new AssertFailed(message + " — expected <" + expected + ">, got <" + actual + ">");
        }

        public static void Near(double expected, double actual, double tolerance, string message)
        {
            if (Math.Abs(expected - actual) > tolerance)
                throw new AssertFailed(message + " — expected " + expected + " ± " + tolerance + ", got " + actual);
        }
    }

    /// <summary>A temp folder deleted on dispose.</summary>
    internal sealed class TempDir : IDisposable
    {
        public TempDir()
        {
            Path = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "multiboxer-tests-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(Path);
        }

        public string Path { get; }

        public string Combine(params string[] parts) => System.IO.Path.Combine(new[] { Path }.Concat(parts).ToArray());

        public void Dispose()
        {
            try
            {
                Directory.Delete(Path, true);
            }
            catch (IOException)
            {
            }
            catch (UnauthorizedAccessException)
            {
            }
        }
    }

    /// <summary>Runs every public static void parameterless method of every *Tests class. Exit code 0 = all passed.</summary>
    internal static class Program
    {
        private static int Main(string[] args)
        {
            // `dotnet run` forwards build switches it does not recognise (e.g. -nodeReuse:false); only a bare word is a filter.
            var filter = args.FirstOrDefault(a => a.Length > 0 && a[0] != '-' && a[0] != '/');
            var tests = typeof(Program).Assembly.GetTypes()
                .Where(t => t.IsClass && t.Name.EndsWith("Tests", StringComparison.Ordinal))
                .OrderBy(t => t.Name, StringComparer.Ordinal)
                .SelectMany(t => t.GetMethods(BindingFlags.Public | BindingFlags.Static)
                    .Where(m => m.ReturnType == typeof(void) && m.GetParameters().Length == 0)
                    .OrderBy(m => m.MetadataToken)
                    .Select(m => (Name: t.Name + "." + m.Name, Method: m)))
                .Where(x => filter == null || x.Name.IndexOf(filter, StringComparison.OrdinalIgnoreCase) >= 0)
                .ToList();

            int failed = 0;
            var total = Stopwatch.StartNew();
            foreach (var (name, method) in tests)
            {
                var sw = Stopwatch.StartNew();
                try
                {
                    method.Invoke(null, null);
                    Console.WriteLine("PASS  " + name + "  (" + sw.ElapsedMilliseconds + " ms)");
                }
                catch (TargetInvocationException ex)
                {
                    failed++;
                    var inner = ex.InnerException ?? ex;
                    Console.WriteLine("FAIL  " + name + ": " + (inner is AssertFailed ? inner.Message : inner.ToString()));
                }
            }
            Console.WriteLine();
            Console.WriteLine((tests.Count - failed) + "/" + tests.Count + " passed in " + total.ElapsedMilliseconds + " ms");
            return failed == 0 && tests.Count > 0 ? 0 : 1;
        }
    }
}
