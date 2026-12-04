use fixture_api::health;

#[test]
fn health_is_ok() {
    assert_eq!(health(), "ok");
}
