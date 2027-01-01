"""A ticket moved because a person asked for it in the channel.

"DEB-42 isn't blocked anymore, move it to In Progress" changes that ticket's status straight away, with no approval card, and the
agent answers in the same thread. The model only says what was asked; code checks that the message names the ticket and the status,
that the person is on the ticket's project, and that the tracker allows the move. Off unless PM_CHAT_CHANGE_PROJECTS names a project.
"""
