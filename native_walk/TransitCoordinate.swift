import Foundation

public struct TransitCoordinate: Codable, Hashable, Sendable {
    public let latitude: Double
    public let longitude: Double
    public init(latitude: Double, longitude: Double) { self.latitude = latitude; self.longitude = longitude }
    public var isValid: Bool { latitude.isFinite && longitude.isFinite && (-90...90).contains(latitude) && (-180...180).contains(longitude) }
    /// Straight-line distance only. Never a walking path, bearing or safe-crossing instruction.
    public func distance(to other: Self) -> Double {
        guard isValid && other.isValid else { return .infinity }
        let radians = Double.pi / 180, deltaLat = (other.latitude - latitude) * radians, deltaLon = (other.longitude - longitude) * radians
        let a = pow(sin(deltaLat / 2), 2) + cos(latitude * radians) * cos(other.latitude * radians) * pow(sin(deltaLon / 2), 2)
        return 6_371_000 * 2 * asin(sqrt(min(1, max(0, a))))
    }
}
