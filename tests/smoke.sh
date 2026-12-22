set -e
B=${1:-http://localhost:8000}
curl -sf $B/health; echo
curl -s -XPOST $B/api/eval/actors -H 'content-type: application/json' \
  -d '{"riders":1,"restaurants":1,"customers":1,"near":{"lat":17.4,"lng":78.48},"rider_capacity":2}'; echo
curl -s -XPOST $B/api/auth/register -H 'content-type: application/json' -d '{"email":"bad","password":"x","role":"admin"}'; echo
