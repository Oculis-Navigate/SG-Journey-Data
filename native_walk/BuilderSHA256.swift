import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import COpenSSL
#endif

/// Only portable boundary in the qualified mobile graph reader snapshot.
/// Both platforms hash the exact same bytes. Linux uses the runner's libcrypto.
enum BuilderSHA256 {
    static func digest(_ bytes:Data)->String {
        #if canImport(CryptoKit)
        return SHA256.hash(data:bytes).map{String(format:"%02x",$0)}.joined()
        #else
        var hash=[UInt8](repeating:0,count:32)
        bytes.withUnsafeBytes{raw in
            _=hash.withUnsafeMutableBufferPointer{out in SHA256(raw.bindMemory(to:UInt8.self).baseAddress,raw.count,out.baseAddress)}
        }
        return hash.map{String(format:"%02x",$0)}.joined()
        #endif
    }
}
