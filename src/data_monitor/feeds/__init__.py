"""One module per feed. Each offers the same parts, so the rest of the code treats them alike:

CATCHES_UP                                    whether past hours are filled in without being asked
NEEDS_CONTACT                                 whether its owner insists on knowing who is calling
AT_ONCE                                       how many hours may be checked at the same time
newest_hour(now)                              the latest hour that can be checked yet
window_for(hour, mode, now)                   the period of time that a check looks at
observe(client, contract, hour, mode, clock)  an "ok" observation, or None if the data is not due
                                              yet; raises FeedError if the feed could not be read
"""

from data_monitor.feeds import gharchive, usgs, wikimedia

FEEDS = {"gharchive": gharchive, "wikimedia": wikimedia, "usgs": usgs}
