import Foundation
import Security
import CryptoKit
@preconcurrency import LocalAuthentication

/// Optional, per-device convenience unlock. A file-based Mac keychain item
/// stores only an enclave-protected key reference, a public key and a sealed
/// 32-byte vault key. No password, path, document or clear key is stored.
/// The enclave enforces the current biometric set, independently of the UI.
/// This route never changes the password-based archive or requires iCloud.
enum VaultTouchID {
    private static let service = "local.pdf.desktop.vault.biometry.v1"

    static var available: Bool {
        let context = LAContext()
        defer { context.invalidate() }
        return SecureEnclave.isAvailable &&
               context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil) &&
               context.biometryType == .touchID
    }

    private struct Record: Codable {
        let device: Data
        let peer: Data
        let box: Data
    }

    private static func query(_ identity: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service, kSecAttrAccount as String: identity]
    }

    private static func load(_ identity: String) throws -> Record {
        var request = query(identity)
        request[kSecReturnData as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(request as CFDictionary, &result)
        guard status != errSecItemNotFound else { throw VaultFailure.notEnrolled }
        guard status == errSecSuccess, let data = result as? Data, data.count <= 16_384,
              let record = try? JSONDecoder().decode(Record.self, from: data),
              !record.device.isEmpty, record.peer.count == 65, record.box.count == 60 else {
            throw VaultFailure.keychain
        }
        return record
    }

    private static func persist(_ record: Record, identity: String) throws {
        let bytes = try JSONEncoder().encode(record)
        guard !bytes.isEmpty, bytes.count <= 16_384 else { throw VaultFailure.keychain }
        let criteria = query(identity)
        var item = criteria
        item[kSecValueData as String] = bytes
        item[kSecAttrLabel as String] = "PDF · Acesso ao cofre com Touch ID"
        try Task.checkCancellation()
        var status = SecItemAdd(item as CFDictionary, nil)
        if status == errSecDuplicateItem {
            try Task.checkCancellation()
            status = SecItemUpdate(criteria as CFDictionary, [kSecValueData as String: bytes] as CFDictionary)
        }
        guard status == errSecSuccess else { throw VaultFailure.keychain }
    }

    static func remove(identity: String) throws {
        guard LibraryFiles.validHash(identity) else { throw VaultFailure.keychain }
        try Task.checkCancellation()
        let status = SecItemDelete(query(identity) as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw VaultFailure.keychain }
    }

    private static func withTouch<Value>(reason: String, action: (LAContext) throws -> Value) async throws -> Value {
        try Task.checkCancellation()
        let context = LAContext()
        defer { context.invalidate() }
        context.localizedFallbackTitle = ""
        context.localizedReason = reason
        guard SecureEnclave.isAvailable,
              context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil),
              context.biometryType == .touchID else { throw VaultFailure.biometric }
        return try await withTaskCancellationHandler(operation: {
            do {
                guard try await context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics,
                                                       localizedReason: reason) else { throw VaultFailure.biometric }
                try Task.checkCancellation()
                return try action(context)
            } catch let error as VaultFailure { throw error }
            catch {
                try Task.checkCancellation()
                throw VaultFailure.biometric
            }
        }, onCancel: { context.invalidate() })
    }

    private static func wrappingKey(_ shared: SharedSecret, identity: String) -> SymmetricKey {
        shared.hkdfDerivedSymmetricKey(using: SHA256.self, salt: Data(identity.utf8),
                                       sharedInfo: Data(service.utf8), outputByteCount: 32)
    }

    /// Only an authenticated Secure Enclave private key can complete the
    /// agreement after the temporary sender key is released.
    private static func seal(_ key: SymmetricKey, identity: String,
                             recipient: P256.KeyAgreement.PublicKey, device: Data) throws -> Record {
        let sender = P256.KeyAgreement.PrivateKey()
        let secret = try sender.sharedSecretFromKeyAgreement(with: recipient)
        let wrapper = wrappingKey(secret, identity: identity)
        var material = key.withUnsafeBytes { Data($0) }
        defer { material.resetBytes(in: material.startIndex..<material.endIndex) }
        guard material.count == 32,
              let box = try AES.GCM.seal(material, using: wrapper, authenticating: Data(identity.utf8)).combined else {
            throw VaultFailure.biometric
        }
        return Record(device: device, peer: sender.publicKey.x963Representation, box: box)
    }

    private static func unseal(_ record: Record, identity: String,
                               agreement: (P256.KeyAgreement.PublicKey) throws -> SharedSecret) throws -> SymmetricKey {
        let peer = try P256.KeyAgreement.PublicKey(x963Representation: record.peer)
        let wrapper = wrappingKey(try agreement(peer), identity: identity)
        let box = try AES.GCM.SealedBox(combined: record.box)
        var material = try AES.GCM.open(box, using: wrapper, authenticating: Data(identity.utf8))
        defer { material.resetBytes(in: material.startIndex..<material.endIndex) }
        guard material.count == 32 else { throw VaultFailure.biometric }
        return SymmetricKey(data: material)
    }

    private static func unlock(_ record: Record, identity: String, context: LAContext) throws -> SymmetricKey {
        let recipient = try SecureEnclave.P256.KeyAgreement.PrivateKey(dataRepresentation: record.device,
                                                                       authenticationContext: context)
        return try unseal(record, identity: identity) { peer in
            try recipient.sharedSecretFromKeyAgreement(with: peer)
        }
    }

    static func store(key: SymmetricKey, identity: String) async throws {
        guard LibraryFiles.validHash(identity) else { throw VaultFailure.keychain }
        try await withTouch(reason: "Autorize o acesso a esta versão do cofre neste Mac.") { context -> Void in
            guard let access = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                                                               [.privateKeyUsage, .biometryCurrentSet], nil) else {
                throw VaultFailure.biometric
            }
            let recipient = try SecureEnclave.P256.KeyAgreement.PrivateKey(compactRepresentable: true,
                                                                           accessControl: access,
                                                                           authenticationContext: context)
            let record = try seal(key, identity: identity, recipient: recipient.publicKey, device: recipient.dataRepresentation)
            guard try unlock(record, identity: identity, context: context) == key else { throw VaultFailure.biometric }
            try Task.checkCancellation()
            try persist(record, identity: identity)
        }
    }

    static func retrieve(identity: String) async throws -> SymmetricKey {
        guard LibraryFiles.validHash(identity) else { throw VaultFailure.keychain }
        try Task.checkCancellation()
        let record = try load(identity)
        return try await withTouch(reason: "Abra o cofre de PDFs neste Mac.") { context -> SymmetricKey in
            try unlock(record, identity: identity, context: context)
        }
    }

    /// The CI runner has neither biometric hardware nor permission to touch
    /// a user's keychain. Exercise the exact wrapping / record / open path
    /// with transient software keys. This does not simulate biometric success.
    static func auditRecord() throws {
        let recipient = P256.KeyAgreement.PrivateKey()
        let key = SymmetricKey(size: .bits256)
        let id = LibraryFiles.hash(Data("Synthetic archive".utf8))
        let sealed = try seal(key, identity: id, recipient: recipient.publicKey, device: Data([1]))
        let bytes = try JSONEncoder().encode(sealed)
        let read = try JSONDecoder().decode(Record.self, from: bytes)
        let restored = try unseal(read, identity: id) { try recipient.sharedSecretFromKeyAgreement(with: $0) }
        guard restored == key, sealed.peer.count == 65, sealed.box.count == 60 else { throw VaultFailure.biometric }
        let other = LibraryFiles.hash(Data("Second archive".utf8))
        let wrong = try? unseal(read, identity: other) { try recipient.sharedSecretFromKeyAgreement(with: $0) }
        guard wrong == nil else { throw VaultFailure.biometric }
    }
}
