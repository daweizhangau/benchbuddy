// Refuses automatic mounts of small USB disks (<= 20 MB, e.g. the DM40's 16 MB
// internal disk), so macOS cannot write housekeeping files to it.
// Every other disk mounts normally. Stop it before `diskutil mount readOnly`.
import Foundation
import DiskArbitration
setvbuf(stdout, nil, _IOLBF, 0)
guard let session = DASessionCreate(kCFAllocatorDefault) else { fatalError("no DiskArbitration session") }
DARegisterDiskMountApprovalCallback(session, nil, { disk, _ in
    let d = (DADiskCopyDescription(disk) as? [String: Any]) ?? [:]
    let size = (d[kDADiskDescriptionMediaSizeKey as String] as? NSNumber)?.int64Value ?? Int64.max
    let proto = d[kDADiskDescriptionDeviceProtocolKey as String] as? String ?? ""
    let bsd = DADiskGetBSDName(disk).map { String(cString: $0) } ?? "?"
    guard proto == "USB", size <= 20_000_000 else { return nil }
    print("HELD \(bsd) size=\(size) vendor=\(d[kDADiskDescriptionDeviceVendorKey as String] ?? "?") model=\(d[kDADiskDescriptionDeviceModelKey as String] ?? "?")")
    return Unmanaged.passRetained(DADissenterCreate(kCFAllocatorDefault, DAReturn(kDAReturnNotPermitted), "read-only guard" as CFString))
}, nil)
DASessionScheduleWithRunLoop(session, CFRunLoopGetMain(), CFRunLoopMode.defaultMode.rawValue)
print("guard ready")
CFRunLoopRun()
