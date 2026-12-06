"""Runtime certification for durable local state storage.

A live ledger is accepted only on a writable, non-volatile filesystem with
working atomic replacement and directory fsync. This is an operational check,
not a guarantee against disk loss; backups remain a separate requirement.
"""
import os
import pathlib
import tempfile

VOLATILE={"tmpfs","ramfs","overlay","squashfs"}

def _unescape_mount(value):
    return value.replace("\\040"," ").replace("\\011","\\t").replace("\\012","\\n").replace("\\134","\\")

def filesystem_for(path, mountinfo="/proc/self/mountinfo"):
    target=pathlib.Path(path).resolve()
    best=None
    try:
        lines=pathlib.Path(mountinfo).read_text().splitlines()
    except OSError as exc:
        raise RuntimeError("mount table unavailable") from exc
    for line in lines:
        fields=line.split()
        if "-" not in fields or len(fields)<7:
            continue
        sep=fields.index("-")
        if sep+1>=len(fields):
            continue
        mountpoint=pathlib.Path(_unescape_mount(fields[4]))
        try:
            target.relative_to(mountpoint)
        except ValueError:
            continue
        if best is None or len(str(mountpoint))>len(str(best[0])):
            best=(mountpoint,fields[sep+1],fields[5])
    if best is None:
        raise RuntimeError("filesystem mount not identified")
    return best[1],best[2]

def certify(directory="/var/lib/zl-futures-bot", mountinfo="/proc/self/mountinfo"):
    root=pathlib.Path(directory)
    if not root.is_absolute() or not root.is_dir():
        raise RuntimeError("durable state directory missing or not absolute")
    fs_type,mount_options=filesystem_for(root,mountinfo)
    if fs_type in VOLATILE or "rw" not in mount_options.split(","):
        raise RuntimeError("state filesystem is volatile or read-only")
    probe=None
    replacement=None
    try:
        fd,name=tempfile.mkstemp(prefix=".live-durability-",dir=str(root))
        probe=pathlib.Path(name)
        with os.fdopen(fd,"w",encoding="utf-8") as stream:
            stream.write("durability-check")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(probe,0o600)
        replacement=probe.with_name(probe.name+".new")
        with replacement.open("w",encoding="utf-8") as stream:
            stream.write("atomic-replacement-check")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(replacement,0o600)
        os.replace(replacement,probe)
        dfd=os.open(root,os.O_RDONLY | getattr(os,"O_DIRECTORY",0))
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
        if probe.read_text(encoding="utf-8")!="atomic-replacement-check":
            raise RuntimeError("durable state read-back mismatch")
        if (probe.stat().st_mode & 0o777)!=0o600:
            raise RuntimeError("durable state permissions are not private")
    except Exception as exc:
        raise RuntimeError("durable state write/fsync/atomic-replace test failed") from exc
    finally:
        for item in (replacement,probe):
            if item is not None:
                try:item.unlink()
                except FileNotFoundError:pass
    return {"ok":True,"filesystem":fs_type,"directory":str(root),
            "atomicReplace":True,"fileFsync":True,"directoryFsync":True,
            "privatePermissions":True}
