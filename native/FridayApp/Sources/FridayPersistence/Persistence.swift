import CryptoKit
import Foundation
import FridayCore
import Security
import SQLite3

public enum HistoryKind: String, Codable, Sendable {
    case transcript
    case screenshot
    case action
    case correction
    case outcome
    case diagnostic
}

public struct HistoryEnvelope: Codable, Sendable, Equatable {
    public let id: String
    public let taskID: TaskID?
    public let turnID: TurnID?
    public let kind: HistoryKind
    public let createdAt: Date
    public let payload: Data

    public init(
        id: String = UUID().uuidString.lowercased(),
        taskID: TaskID? = nil,
        turnID: TurnID? = nil,
        kind: HistoryKind,
        createdAt: Date = Date(),
        payload: Data
    ) {
        self.id = id
        self.taskID = taskID
        self.turnID = turnID
        self.kind = kind
        self.createdAt = createdAt
        self.payload = payload
    }
}

public enum ProcedureStatus: String, Codable, CaseIterable, Sendable {
    case candidate
    case tested
    case trusted
    case quarantined
}

public struct ProcedureRecord: Codable, Sendable, Equatable {
    public let procedureID: ProcedureID
    public var name: String
    public var appBundleID: String
    public var appVersion: String
    public var macOSVersion: String
    public var fingerprint: String
    public var status: ProcedureStatus
    public var successes: Int
    public var failures: Int
    public var encryptedTemplate: Data
    public var updatedAt: Date

    public init(
        procedureID: ProcedureID = ProcedureID(),
        name: String,
        appBundleID: String,
        appVersion: String,
        macOSVersion: String,
        fingerprint: String,
        status: ProcedureStatus = .candidate,
        successes: Int = 1,
        failures: Int = 0,
        encryptedTemplate: Data,
        updatedAt: Date = Date()
    ) {
        self.procedureID = procedureID
        self.name = name
        self.appBundleID = appBundleID
        self.appVersion = appVersion
        self.macOSVersion = macOSVersion
        self.fingerprint = fingerprint
        self.status = status
        self.successes = successes
        self.failures = failures
        self.encryptedTemplate = encryptedTemplate
        self.updatedAt = updatedAt
    }
}

public enum PersistenceError: Error, LocalizedError {
    case keychain(OSStatus)
    case database(String)
    case invalidCiphertext

    public var errorDescription: String? {
        switch self {
        case let .keychain(status): "Keychain operation failed with status \(status)."
        case let .database(message): "History database failed: \(message)"
        case .invalidCiphertext: "Encrypted history could not be opened."
        }
    }
}

public struct KeychainKeyStore: Sendable {
    private let service: String
    private let account: String

    public init(
        service: String = "ai.prosus.friday.native.history",
        account: String = "local-encryption-key"
    ) {
        self.service = service
        self.account = account
    }

    public func loadOrCreate() throws -> SymmetricKey {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecSuccess, let data = result as? Data {
            return SymmetricKey(data: data)
        }
        guard status == errSecItemNotFound else {
            throw PersistenceError.keychain(status)
        }

        let key = SymmetricKey(size: .bits256)
        let data = key.withUnsafeBytes { Data($0) }
        let add: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
            kSecValueData as String: data,
        ]
        let addStatus = SecItemAdd(add as CFDictionary, nil)
        guard addStatus == errSecSuccess else {
            throw PersistenceError.keychain(addStatus)
        }
        return key
    }
}

public struct KeychainSecretStore: Sendable {
    private let service: String

    public init(service: String = "ai.prosus.friday.native.credentials") {
        self.service = service
    }

    public func string(for account: String) throws -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = result as? Data else {
            throw PersistenceError.keychain(status)
        }
        return String(data: data, encoding: .utf8)
    }

    public func set(_ value: String, for account: String) throws {
        let data = Data(value.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        let attributes: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]
        let status = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            var add = query
            add.merge(attributes) { _, new in new }
            let addStatus = SecItemAdd(add as CFDictionary, nil)
            guard addStatus == errSecSuccess else {
                throw PersistenceError.keychain(addStatus)
            }
        } else if status != errSecSuccess {
            throw PersistenceError.keychain(status)
        }
    }

    public func delete(_ account: String) throws {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw PersistenceError.keychain(status)
        }
    }
}

public actor EncryptedHistoryStore {
    private let databaseURL: URL
    private let key: SymmetricKey
    private let handle: SQLiteHandle
    private var database: OpaquePointer? { handle.pointer }
    private let encoder = JSONEncoder()
    private let decoder = JSONDecoder()

    public init(
        databaseURL: URL? = nil,
        keyStore: KeychainKeyStore = KeychainKeyStore()
    ) throws {
        let applicationSupport = try FileManager.default.url(
            for: .applicationSupportDirectory,
            in: .userDomainMask,
            appropriateFor: nil,
            create: true
        )
        let directory = applicationSupport.appendingPathComponent("FridayNative", isDirectory: true)
        try FileManager.default.createDirectory(
            at: directory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )
        self.databaseURL = databaseURL ?? directory.appendingPathComponent("history.sqlite3")
        key = try keyStore.loadOrCreate()
        let opened = try Self.openDatabase(at: self.databaseURL)
        handle = SQLiteHandle(opened)
        try Self.bootstrap(opened)
    }

    public func append(_ envelope: HistoryEnvelope) throws {
        let plaintext = try encoder.encode(envelope)
        let ciphertext = try encrypt(plaintext)
        try execute(
            """
            INSERT INTO history(id, task_id, turn_id, kind, created_at, ciphertext)
            VALUES(?, ?, ?, ?, ?, ?)
            """,
            bindings: [
                .text(envelope.id),
                .text(envelope.taskID?.rawValue),
                .text(envelope.turnID?.rawValue),
                .text(envelope.kind.rawValue),
                .double(envelope.createdAt.timeIntervalSince1970),
                .blob(ciphertext),
            ]
        )
    }

    public func recent(limit: Int = 100) throws -> [HistoryEnvelope] {
        let rows = try query(
            "SELECT ciphertext FROM history ORDER BY created_at DESC LIMIT ?",
            bindings: [.int(max(1, min(limit, 1_000)))]
        )
        return try rows.compactMap { row in
            guard case let .blob(ciphertext)? = row.first else { return nil }
            let plaintext = try decrypt(ciphertext)
            return try decoder.decode(HistoryEnvelope.self, from: plaintext)
        }
    }

    public func deleteHistory(olderThan date: Date? = nil) throws {
        if let date {
            try execute(
                "DELETE FROM history WHERE created_at < ?",
                bindings: [.double(date.timeIntervalSince1970)]
            )
        } else {
            try execute("DELETE FROM history", bindings: [])
        }
    }

    public func upsertProcedure(_ procedure: ProcedureRecord) throws {
        let plaintext = try encoder.encode(procedure)
        let ciphertext = try encrypt(plaintext)
        try execute(
            """
            INSERT INTO procedures(id, bundle_id, fingerprint, status, updated_at, ciphertext)
            VALUES(?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                bundle_id=excluded.bundle_id,
                fingerprint=excluded.fingerprint,
                status=excluded.status,
                updated_at=excluded.updated_at,
                ciphertext=excluded.ciphertext
            """,
            bindings: [
                .text(procedure.procedureID.rawValue),
                .text(procedure.appBundleID),
                .text(procedure.fingerprint),
                .text(procedure.status.rawValue),
                .double(procedure.updatedAt.timeIntervalSince1970),
                .blob(ciphertext),
            ]
        )
    }

    public func procedures(bundleID: String? = nil) throws -> [ProcedureRecord] {
        let sql: String
        let bindings: [SQLiteValue]
        if let bundleID {
            sql = "SELECT ciphertext FROM procedures WHERE bundle_id=? ORDER BY updated_at DESC"
            bindings = [.text(bundleID)]
        } else {
            sql = "SELECT ciphertext FROM procedures ORDER BY updated_at DESC"
            bindings = []
        }
        return try query(sql, bindings: bindings).compactMap { row in
            guard case let .blob(ciphertext)? = row.first else { return nil }
            return try decoder.decode(ProcedureRecord.self, from: decrypt(ciphertext))
        }
    }

    private static func openDatabase(at url: URL) throws -> OpaquePointer {
        var opened: OpaquePointer?
        if sqlite3_open_v2(
            url.path,
            &opened,
            SQLITE_OPEN_CREATE | SQLITE_OPEN_READWRITE | SQLITE_OPEN_FULLMUTEX,
            nil
        ) != SQLITE_OK {
            let message = opened.map { String(cString: sqlite3_errmsg($0)) }
                ?? "Database is unavailable."
            sqlite3_close(opened)
            throw PersistenceError.database(message)
        }
        guard let opened else {
            throw PersistenceError.database("Database is unavailable.")
        }
        return opened
    }

    private static func bootstrap(_ database: OpaquePointer) throws {
        let statements = [
            "PRAGMA journal_mode=WAL",
            "PRAGMA foreign_keys=ON",
            """
            CREATE TABLE IF NOT EXISTS history(
                id TEXT PRIMARY KEY NOT NULL,
                task_id TEXT,
                turn_id TEXT,
                kind TEXT NOT NULL,
                created_at REAL NOT NULL,
                ciphertext BLOB NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_history_created ON history(created_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS procedures(
                id TEXT PRIMARY KEY NOT NULL,
                bundle_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                status TEXT NOT NULL,
                updated_at REAL NOT NULL,
                ciphertext BLOB NOT NULL
            )
            """,
        ]
        for statement in statements {
            var message: UnsafeMutablePointer<CChar>?
            let result = sqlite3_exec(database, statement, nil, nil, &message)
            if result != SQLITE_OK {
                let detail = message.map { String(cString: $0) }
                    ?? String(cString: sqlite3_errmsg(database))
                sqlite3_free(message)
                throw PersistenceError.database(detail)
            }
        }
    }

    private func encrypt(_ plaintext: Data) throws -> Data {
        let sealed = try AES.GCM.seal(plaintext, using: key)
        guard let combined = sealed.combined else {
            throw PersistenceError.invalidCiphertext
        }
        return combined
    }

    private func decrypt(_ ciphertext: Data) throws -> Data {
        let box = try AES.GCM.SealedBox(combined: ciphertext)
        return try AES.GCM.open(box, using: key)
    }

    private func execute(_ sql: String, bindings: [SQLiteValue]) throws {
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(database, sql, -1, &statement, nil) == SQLITE_OK else {
            throw PersistenceError.database(lastError())
        }
        defer { sqlite3_finalize(statement) }
        try bind(bindings, to: statement)
        guard sqlite3_step(statement) == SQLITE_DONE else {
            throw PersistenceError.database(lastError())
        }
    }

    private func query(_ sql: String, bindings: [SQLiteValue]) throws -> [[SQLiteValue]] {
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(database, sql, -1, &statement, nil) == SQLITE_OK else {
            throw PersistenceError.database(lastError())
        }
        defer { sqlite3_finalize(statement) }
        try bind(bindings, to: statement)
        var rows: [[SQLiteValue]] = []
        while sqlite3_step(statement) == SQLITE_ROW {
            var row: [SQLiteValue] = []
            for index in 0..<sqlite3_column_count(statement) {
                switch sqlite3_column_type(statement, index) {
                case SQLITE_INTEGER:
                    row.append(.int(Int(sqlite3_column_int64(statement, index))))
                case SQLITE_FLOAT:
                    row.append(.double(sqlite3_column_double(statement, index)))
                case SQLITE_TEXT:
                    row.append(.text(String(cString: sqlite3_column_text(statement, index))))
                case SQLITE_BLOB:
                    let count = Int(sqlite3_column_bytes(statement, index))
                    let pointer = sqlite3_column_blob(statement, index)
                    row.append(.blob(pointer.map { Data(bytes: $0, count: count) } ?? Data()))
                default:
                    row.append(.null)
                }
            }
            rows.append(row)
        }
        return rows
    }

    private func bind(_ values: [SQLiteValue], to statement: OpaquePointer?) throws {
        let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        for (offset, value) in values.enumerated() {
            let index = Int32(offset + 1)
            let result: Int32
            switch value {
            case .null:
                result = sqlite3_bind_null(statement, index)
            case let .int(number):
                result = sqlite3_bind_int64(statement, index, sqlite3_int64(number))
            case let .double(number):
                result = sqlite3_bind_double(statement, index, number)
            case let .text(optional):
                if let text = optional {
                    result = sqlite3_bind_text(statement, index, text, -1, transient)
                } else {
                    result = sqlite3_bind_null(statement, index)
                }
            case let .blob(data):
                result = data.withUnsafeBytes { raw in
                    sqlite3_bind_blob(statement, index, raw.baseAddress, Int32(data.count), transient)
                }
            }
            guard result == SQLITE_OK else {
                throw PersistenceError.database(lastError())
            }
        }
    }

    private func lastError() -> String {
        database.map { String(cString: sqlite3_errmsg($0)) } ?? "Database is unavailable."
    }
}

private enum SQLiteValue {
    case null
    case int(Int)
    case double(Double)
    case text(String?)
    case blob(Data)
}

private final class SQLiteHandle: @unchecked Sendable {
    let pointer: OpaquePointer

    init(_ pointer: OpaquePointer) {
        self.pointer = pointer
    }

    deinit {
        sqlite3_close(pointer)
    }
}

public actor ProcedureMiner {
    private let store: EncryptedHistoryStore

    public init(store: EncryptedHistoryStore) {
        self.store = store
    }

    public func recordSuccess(
        name: String,
        bundleID: String,
        appVersion: String,
        macOSVersion: String,
        fingerprint: String,
        template: Data
    ) async throws -> ProcedureRecord {
        let existing = try await store.procedures(bundleID: bundleID)
            .first { $0.fingerprint == fingerprint && $0.name == name }
        if var record = existing {
            record.successes += 1
            record.failures = 0
            record.updatedAt = Date()
            record.status = record.successes >= 5 ? .trusted : record.successes >= 2 ? .tested : .candidate
            try await store.upsertProcedure(record)
            return record
        }
        let record = ProcedureRecord(
            name: name,
            appBundleID: bundleID,
            appVersion: appVersion,
            macOSVersion: macOSVersion,
            fingerprint: fingerprint,
            encryptedTemplate: template
        )
        try await store.upsertProcedure(record)
        return record
    }

    public func recordFailure(procedureID: ProcedureID) async throws -> ProcedureRecord? {
        guard var record = try await store.procedures().first(where: { $0.procedureID == procedureID }) else {
            return nil
        }
        record.failures += 1
        record.status = .quarantined
        record.updatedAt = Date()
        try await store.upsertProcedure(record)
        return record
    }
}
