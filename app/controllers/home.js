/**
 * GET /
 * Home page.
 */
exports.index = (req, res) => {
  res.render('home', {
    title: 'Home',
    dedicated: process.env.RUN_DEDICATED == "yes" ? 1 : 0
  });
};
