// Runs once, when the database is empty. The API's user can read and write its own database
// and nothing else, so a leaked API password does not give away the whole server.
const { APP_DATABASE, APP_USER, APP_PASSWORD } = process.env;
db.getSiblingDB(APP_DATABASE).createUser({
  user: APP_USER,
  pwd: APP_PASSWORD,
  roles: [{ role: "readWrite", db: APP_DATABASE }],
});
