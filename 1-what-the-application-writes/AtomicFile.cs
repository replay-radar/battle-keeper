namespace WotReplayRadar.Library.Adapters.Persistence;

/// <summary>Replaces a file as a whole, so that a cut-short write never leaves half of one.</summary>
internal static class AtomicFile
{
    /// <summary>
    /// Writes a temporary file in the target's folder, creating the folder when missing, and replaces the target with
    /// it once its bytes are on disk. A failed or cancelled write leaves the target as it was.
    /// </summary>
    /// <param name="path">The full path of the file to write or replace.</param>
    /// <param name="write">Writes the content.</param>
    /// <param name="cancellationToken">Cancels the write.</param>
    internal static async Task WriteAsync(
        string path, Func<Stream, CancellationToken, Task> write, CancellationToken cancellationToken)
    {
        var directory = Path.GetDirectoryName(path)!;
        Directory.CreateDirectory(directory);
        var temporary = Path.Combine(directory, $".{Path.GetFileName(path)}.{Guid.NewGuid():N}.tmp");
        try
        {
            await using (var stream = new FileStream(
                             temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None, 4096, useAsync: true))
            {
                await write(stream, cancellationToken).ConfigureAwait(false);

                // The replacement must not become the file before its bytes are on disk.
                await stream.FlushAsync(cancellationToken).ConfigureAwait(false);
                stream.Flush(flushToDisk: true);
            }

            if (File.Exists(path))
            {
                File.Replace(temporary, path, null);
            }
            else
            {
                File.Move(temporary, path);
            }
        }
        catch
        {
            TryDelete(temporary);
            throw;
        }
    }

    /// <summary>Deletes a file where it can be deleted; one that cannot stays.</summary>
    /// <param name="path">The file; it need not exist.</param>
    internal static void TryDelete(string path)
    {
        try
        {
            File.Delete(path);
        }
        catch (IOException)
        {
            // A stray file is harmless; whatever led here is the failure to report.
        }
        catch (UnauthorizedAccessException)
        {
            // Same: a file that cannot be removed must not hide the original failure.
        }
    }
}
